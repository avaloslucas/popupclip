#!/usr/bin/env bash
# ==============================================================================
# PopupClip — fixit.sh (Auditoría, Reparación y Autoaprendizaje Continuo)
# ==============================================================================
# Uso:
#   ./scripts/fixit.sh --quick       # Auditoría rápida (sin pruebas en vivo del compositor)
#   ./scripts/fixit.sh --full        # Auditoría completa (incluye verificación Wayland/Hyprland en vivo)
#   ./scripts/fixit.sh --repair      # Reparación determinista de higiene, permisos y a11y
#   ./scripts/fixit.sh --auto        # Auditoría --full + autorreparación + convergencia FAIL=0
#   ./scripts/fixit.sh --list-rules  # Lista las reglas de regresión aprendidas
#   ./scripts/fixit.sh --learn <categoria> "<descripcion>" \
#       [--id <slug>] [--type regex_present|regex_absent|file_exists|file_absent|unittest_case|note] \
#       [--path <ruta_relativa>] [--pattern <regex>] [--test <dotted.unittest>] \
#       [--exclude <ruta1,ruta2>] [--force]
# ==============================================================================

set -uo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
ROOT_DIR="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)"
RULES_FILE="$ROOT_DIR/scripts/fixit_rules.json"
VERSION_FILE="$ROOT_DIR/VERSION"

export PYTHONDONTWRITEBYTECODE=1

PASS=0
WARN=0
FAIL=0

if [ -t 1 ]; then
    C_GREEN=$'\033[1;32m'
    C_YELLOW=$'\033[1;33m'
    C_RED=$'\033[1;31m'
    C_BLUE=$'\033[1;34m'
    C_CYAN=$'\033[1;36m'
    C_RESET=$'\033[0m'
else
    C_GREEN="" C_YELLOW="" C_RED="" C_BLUE="" C_CYAN="" C_RESET=""
fi

ok()      { PASS=$((PASS + 1)); printf "  %s[PASS]%s %s\n" "$C_GREEN" "$C_RESET" "$1"; }
warn()    { WARN=$((WARN + 1)); printf "  %s[WARN]%s %s\n" "$C_YELLOW" "$C_RESET" "$1"; }
fail()    { FAIL=$((FAIL + 1)); printf "  %s[FAIL]%s %s\n" "$C_RED" "$C_RESET" "$1"; }
section() { printf "\n%s=== %s ===%s\n" "$C_BLUE" "$1" "$C_RESET"; }
info()    { printf "  %s[INFO]%s %s\n" "$C_CYAN" "$C_RESET" "$1"; }

usage() {
    cat <<'EOF'
Uso: ./scripts/fixit.sh [OPCIÓN]

Modos de auditoría y reparación:
  --quick        Auditoría estática, dependencias, unit tests, AppImage, hardening y reglas aprendidas
  --full         Todo lo de --quick + pruebas en vivo de Wayland/Hyprland (layer-shell, PRIMARY clear, IPC)
  --repair       Repara artefactos temporales, permisos (scripts/config/socket) y accesibilidad AT-SPI2
  --auto         Ejecuta --full; si hay fallos repara automáticamente y re-audita hasta converger (FAIL=0)

Autoaprendizaje (para agentes y desarrolladores tras corregir un bug):
  --list-rules   Muestra todas las reglas aprendidas en scripts/fixit_rules.json
  --learn <cat> "<desc>" [opciones]
                 Registra una nueva regla de regresión verificable automáticamente:
                   --id <slug>             Identificador único (opcional, autogenerado)
                   --type <tipo>           regex_present | regex_absent | file_exists | file_absent | unittest_case | note
                   --path <ruta_relativa>  Archivo o carpeta dentro del repo (para regex_* y file_*)
                   --pattern <regex>       Expresión regular Python (para regex_present / regex_absent)
                   --test <dotted_target>  Test unittest (para unittest_case)
                   --exclude <csv>         Rutas relativas a excluir (opcional)
                   --force                 Guardar incluso si la validación inmediata falla
EOF
}

# ==============================================================================
# AUTOAPRENDIZAJE (--learn y --list-rules)
# ==============================================================================

cmd_list_rules() {
    python3 - "$RULES_FILE" <<'PY'
import json, sys
from pathlib import Path

path = Path(sys.argv[1])
if not path.is_file():
    print("No existe fixit_rules.json")
    sys.exit(1)
data = json.loads(path.read_text(encoding="utf-8"))
rules = data.get("rules", [])
print(f"Reglas aprendidas en {path.name}: {len(rules)}")
for i, r in enumerate(rules, 1):
    rid = r.get("id", "?")
    cat = r.get("category", "?")
    rtype = r.get("type", "?")
    date = r.get("date", "?")
    desc = r.get("description", "")
    print(f"  {i:2d}. [{date}] ({cat}/{rtype}) {rid}: {desc}")
PY
}

cmd_learn() {
    if [ "$#" -lt 2 ]; then
        echo "Error: --learn requiere <categoria> \"<descripcion>\"" >&2
        usage >&2
        exit 2
    fi
    local category="$1"
    local description="$2"
    shift 2

    local rule_id=""
    local rule_type="note"
    local rule_path=""
    local rule_pattern=""
    local rule_test=""
    local rule_exclude=""
    local force="0"

    while [ "$#" -gt 0 ]; do
        case "$1" in
            --id)      rule_id="${2:-}"; shift 2 ;;
            --type)    rule_type="${2:-}"; shift 2 ;;
            --path)    rule_path="${2:-}"; shift 2 ;;
            --pattern) rule_pattern="${2:-}"; shift 2 ;;
            --test)    rule_test="${2:-}"; shift 2 ;;
            --exclude) rule_exclude="${2:-}"; shift 2 ;;
            --force)   force="1"; shift ;;
            *)
                echo "Error: opción desconocida para --learn: $1" >&2
                exit 2
                ;;
        esac
    done

    python3 - "$ROOT_DIR" "$RULES_FILE" "$SCRIPT_PATH" \
        "$category" "$description" "$rule_id" "$rule_type" \
        "$rule_path" "$rule_pattern" "$rule_test" "$rule_exclude" "$force" <<'PY'
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

(
    root_s,
    rules_s,
    script_s,
    category,
    description,
    rule_id,
    rule_type,
    rule_path,
    rule_pattern,
    rule_test,
    rule_exclude,
    force_s,
) = sys.argv[1:13]

root = Path(root_s)
rules_path = Path(rules_s)
script_path = Path(script_s)
force = force_s == "1"

valid_types = {"regex_present", "regex_absent", "file_exists", "file_absent", "unittest_case", "note"}
if rule_type not in valid_types:
    print(f"Error: --type inválido '{rule_type}'. Válidos: {', '.join(sorted(valid_types))}", file=sys.stderr)
    sys.exit(2)

if rule_type in {"regex_present", "regex_absent"}:
    if not rule_path or not rule_pattern:
        print(f"Error: --type {rule_type} requiere --path y --pattern", file=sys.stderr)
        sys.exit(2)
    try:
        re.compile(rule_pattern)
    except re.error as exc:
        print(f"Error: regex inválida en --pattern: {exc}", file=sys.stderr)
        sys.exit(2)
elif rule_type in {"file_exists", "file_absent"}:
    if not rule_path:
        print(f"Error: --type {rule_type} requiere --path", file=sys.stderr)
        sys.exit(2)
elif rule_type == "unittest_case":
    if not rule_test:
        print("Error: --type unittest_case requiere --test", file=sys.stderr)
        sys.exit(2)

def slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:48] or "rule"

if not rule_id:
    rule_id = f"{slugify(category)}-{slugify(description)}"

today = datetime.date.today().isoformat()
rule: dict = {
    "id": rule_id,
    "date": today,
    "category": category.strip().lower(),
    "description": description.strip(),
    "type": rule_type,
}
if rule_path:
    rule["path"] = rule_path
if rule_pattern:
    rule["pattern"] = rule_pattern
if rule_test:
    rule["test"] = rule_test
if rule_exclude:
    rule["exclude_paths"] = [p.strip() for p in rule_exclude.split(",") if p.strip()]

def iter_target_files(rel_path: str, excludes: list[str]) -> list[Path]:
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return []
    excl_set = {e.strip("/") for e in excludes}
    if target.is_file():
        return [target]
    if target.is_dir():
        files = []
        for p in sorted(target.rglob("*")):
            if not p.is_file():
                continue
            if "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(root))
            if any(rel == ex or rel.startswith(ex + "/") for ex in excl_set):
                continue
            if p.suffix in {".py", ".sh", ".xml", ".json", ".md", ".c", ".desktop", ""}:
                files.append(p)
        return files
    return []

def eval_rule(r: dict) -> tuple[bool, str]:
    rtype = r["type"]
    if rtype == "note":
        return True, "lección registrada"
    if rtype == "file_exists":
        ok = (root / r["path"]).exists()
        return ok, f"existe {r['path']}" if ok else f"falta {r['path']}"
    if rtype == "file_absent":
        ok = not (root / r["path"]).exists()
        return ok, f"ausente {r['path']}" if ok else f"todavía existe {r['path']}"
    if rtype in {"regex_present", "regex_absent"}:
        rx = re.compile(r["pattern"], re.MULTILINE)
        files = iter_target_files(r["path"], r.get("exclude_paths", []))
        if not files:
            return False, f"ruta sin archivos: {r['path']}"
        matches = []
        for f in files:
            try:
                txt = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if rx.search(txt):
                matches.append(str(f.relative_to(root)))
        if rtype == "regex_present":
            return (bool(matches), f"coincide en {', '.join(matches[:3])}" if matches else f"patrón no encontrado en {r['path']}")
        else:
            return (not matches, f"ausente en {r['path']}" if not matches else f"patrón prohibido hallado en {', '.join(matches[:3])}")
    if rtype == "unittest_case":
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        res = subprocess.run(
            [sys.executable, "-m", "unittest", r["test"]],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return (res.returncode == 0, "unittest OK" if res.returncode == 0 else (res.stderr or res.stdout).strip().splitlines()[-1])
    return False, f"tipo desconocido: {rtype}"

passed, detail = eval_rule(rule)
if not passed and not force:
    print(f"Error: la nueva regla '{rule_id}' NO pasa en el estado actual ({detail}).", file=sys.stderr)
    print("Corregí el bug primero o usá --force si querés registrarla de todos modos.", file=sys.stderr)
    sys.exit(1)

if rules_path.is_file():
    data = json.loads(rules_path.read_text(encoding="utf-8"))
else:
    data = {"schema_version": 1, "project": "PopupClip", "rules": []}

rules = data.setdefault("rules", [])
updated = False
for idx, existing in enumerate(rules):
    if existing.get("id") == rule_id:
        rules[idx] = rule
        updated = True
        break
if not updated:
    rules.append(rule)

tmp = rules_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
os.replace(tmp, rules_path)

# Registrar también una línea legible en el bloque LECCIONES APRENDIDAS del propio fixit.sh
marker = "# END_LECCIONES_APRENDIDAS"
lesson_line = f"# [{today}] ({rule['category']}/{rule_id}) {rule['description']}"
script_txt = script_path.read_text(encoding="utf-8")
if marker in script_txt and f"({rule['category']}/{rule_id})" not in script_txt:
    new_script = script_txt.replace(marker, lesson_line + "\n" + marker, 1)
    tmp_sh = script_path.with_suffix(".sh.tmp")
    tmp_sh.write_text(new_script, encoding="utf-8")
    os.chmod(tmp_sh, 0o755)
    os.replace(tmp_sh, script_path)

action = "actualizada" if updated else "aprendida"
print(f"[fixit --learn] Regla {action}: {rule_id} ({rule_type}) -> {'PASS' if passed else 'FORCED'} ({detail})")
PY
}

# ==============================================================================
# REPARACIÓN DETERMINISTA (--repair)
# ==============================================================================

run_repair() {
    section "AUTO-REPARACIÓN DETERMINISTA (--repair)"

    # 1. Limpiar artefactos temporales y basura dentro del repo
    local removed=0
    while IFS= read -r -d '' p; do
        rm -rf "$p"
        removed=$((removed + 1))
    done < <(find "$ROOT_DIR" -depth \( -name "__pycache__" -o -name "*.pyc" -o -name "*.conflict-*" \) -print0 2>/dev/null)
    if [ -d "$ROOT_DIR/build" ]; then
        rm -rf "$ROOT_DIR/build"
        removed=$((removed + 1))
    fi
    info "Artefactos temporales eliminados: $removed"

    # 2. Limpiar AppImages antiguos en dist/ si coexisten con la versión actual
    if [ -f "$VERSION_FILE" ] && [ -d "$ROOT_DIR/dist" ]; then
        local cur_ver
        cur_ver="$(tr -d '[:space:]' < "$VERSION_FILE")"
        local arch
        arch="$(uname -m)"
        local expected_ai="PopupClip-${cur_ver}-${arch}.AppImage"
        if [ -f "$ROOT_DIR/dist/$expected_ai" ]; then
            find "$ROOT_DIR/dist" -maxdepth 1 -type f \( -name "PopupClip-*.AppImage" -o -name "PopupClip-*.AppImage.sha256" \) \
                ! -name "$expected_ai" ! -name "${expected_ai}.sha256" -delete 2>/dev/null || true
            if [ ! -f "$ROOT_DIR/dist/${expected_ai}.sha256" ]; then
                (cd "$ROOT_DIR/dist" && sha256sum "$expected_ai" > "${expected_ai}.sha256")
            fi
        fi
    fi

    # 3. Permisos de scripts ejecutables y sin archivos world-writable
    chmod 755 "$ROOT_DIR"/scripts/*.sh "$ROOT_DIR/scripts/appimage-setup" 2>/dev/null || true
    find "$ROOT_DIR" -type f -perm -0002 -exec chmod o-w {} + 2>/dev/null || true

    # 4. Permisos seguros (600) en configuración y socket de instancia única
    local cfg_file="${XDG_CONFIG_HOME:-$HOME/.config}/popupclip/config.json"
    if [ -f "$cfg_file" ]; then
        chmod 600 "$cfg_file" 2>/dev/null || true
    fi
    local sock_file="${XDG_RUNTIME_DIR:-/tmp}/popupclip.sock"
    if [ -S "$sock_file" ]; then
        chmod 600 "$sock_file" 2>/dev/null || true
    fi

    # 5. Activar accesibilidad AT-SPI2 (Freedesktop D-Bus) si hay sesión activa
    if [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] && command -v gdbus >/dev/null 2>&1; then
        gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus \
            --method org.freedesktop.DBus.Properties.Set org.a11y.Status IsEnabled "<true>" >/dev/null 2>&1 || true
    fi

    info "Reparación finalizada."
}

# ==============================================================================
# PILAR 1: SAST, LINTING, SEMVER E INVARIANTES 100% WAYLAND
# ==============================================================================

pillar_1_sast() {
    section "PILAR 1: SAST, LINTING, SEMVER E INVARIANTES 100% WAYLAND"

    # 1.1 Sintaxis bash en todos los scripts
    local sh_err=0
    for f in "$ROOT_DIR"/scripts/*.sh "$ROOT_DIR/scripts/appimage-setup"; do
        [ -f "$f" ] || continue
        if ! bash -n "$f" 2>/dev/null; then
            fail "Error de sintaxis bash en ${f#$ROOT_DIR/}"
            sh_err=1
        fi
    done
    [ "$sh_err" -eq 0 ] && ok "Sintaxis bash válida en todos los scripts"

    # 1.2 Compilación Python (sin escribir .pyc)
    if python3 - "$ROOT_DIR" <<'PY'
import ast, pathlib, sys
root = pathlib.Path(sys.argv[1])
errors = []
for sub in ("popupclip", "tests"):
    for p in sorted((root / sub).rglob("*.py")):
        try:
            src = p.read_text(encoding="utf-8")
            ast.parse(src, filename=str(p))
            compile(src, str(p), "exec")
        except SyntaxError as exc:
            errors.append(f"{p.relative_to(root)}:{exc.lineno}: {exc.msg}")
if errors:
    print("\n".join(errors))
    sys.exit(1)
PY
    then
        ok "Compilación AST/bytecode Python 100% limpia (popupclip/ y tests/)"
    else
        fail "Errores de sintaxis Python detectados"
    fi

    # 1.3 Auditoría AST: imports sin usar, shell=True, eval/exec/pickle, rutas /home/<user> hardcodeadas
    local ast_out
    if ast_out="$(python3 - "$ROOT_DIR" <<'PY'
import ast, pathlib, re, sys

root = pathlib.Path(sys.argv[1])
issues = []

for p in sorted((root / "popupclip").rglob("*.py")):
    src = p.read_text(encoding="utf-8")
    rel = str(p.relative_to(root))
    tree = ast.parse(src, filename=rel)

    # Unused imports
    imported = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported[alias.asname or alias.name.split(".")[0]] = node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            for alias in node.names:
                if alias.name != "*":
                    imported[alias.asname or alias.name] = node.lineno

    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for name in imported:
                if name in node.value:
                    used.add(name)
    for name, lineno in imported.items():
        if name not in used:
            issues.append(f"{rel}:{lineno}: import sin usar '{name}'")

    # Dangerous patterns: shell=True, eval(), exec(), pickle
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                issues.append(f"{rel}:{node.lineno}: llamada insegura {node.func.id}()")
            for kw in node.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    issues.append(f"{rel}:{node.lineno}: subprocess con shell=True")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pickle":
                    issues.append(f"{rel}:{node.lineno}: uso prohibido de pickle")

    # Hardcoded home path
    if re.search(r"/home/[a-zA-Z0-9._-]+/", src):
        issues.append(f"{rel}: ruta /home/<usuario>/ hardcodeada")

if issues:
    print("\n".join(issues))
    sys.exit(1)
PY
    )"; then
        ok "SAST Python limpio (0 imports sin usar, 0 shell=True, 0 eval/exec/pickle, 0 rutas /home hardcodeadas)"
    else
        fail "Hallazgos SAST en popupclip/: $(printf '%s' "$ast_out" | tr '\n' '; ')"
    fi

    # 1.4 Consistencia SemVer (VERSION == __init__.py == appdata.xml == CHANGELOG.md)
    local ver_out
    if ver_out="$(python3 - "$ROOT_DIR" <<'PY'
import re, sys
from pathlib import Path

root = Path(sys.argv[1])
v_file = (root / "VERSION").read_text(encoding="utf-8").strip()
if not re.fullmatch(r"\d+\.\d+\.\d+", v_file):
    print(f"VERSION no es SemVer válido: {v_file!r}")
    sys.exit(1)

init_txt = (root / "popupclip" / "__init__.py").read_text(encoding="utf-8")
m_init = re.search(r'__version__\s*=\s*"([^"]+)"', init_txt)
v_init = m_init.group(1) if m_init else ""

appdata_txt = (root / "data" / "dev.popupclip.PopupClip.appdata.xml").read_text(encoding="utf-8")
m_app = re.search(r'<release\s+version="([^"]+)"', appdata_txt)
v_app = m_app.group(1) if m_app else ""

chg_txt = (root / "CHANGELOG.md").read_text(encoding="utf-8")
m_chg = re.search(r"^##\s+\[([^\]]+)\]", chg_txt, re.MULTILINE)
v_chg = m_chg.group(1) if m_chg else ""

if not (v_file == v_init == v_app == v_chg):
    print(f"Desfase SemVer: VERSION={v_file}, __init__={v_init}, appdata={v_app}, CHANGELOG={v_chg}")
    sys.exit(1)
print(v_file)
PY
    )"; then
        ok "Versionado SemVer sincronizado en todos los archivos: v${ver_out}"
    else
        fail "$ver_out"
    fi

    # 1.5 Validación AppStream
    if command -v appstreamcli >/dev/null 2>&1; then
        if appstreamcli validate --no-net "$ROOT_DIR/data/dev.popupclip.PopupClip.appdata.xml" >/dev/null 2>&1; then
            ok "Metadatos AppStream válidos (appstreamcli validate --no-net)"
        else
            fail "Falló appstreamcli validate --no-net en dev.popupclip.PopupClip.appdata.xml"
        fi
    else
        warn "appstreamcli no instalado; validación AppStream omitida"
    fi

    # 1.6 Compilación limpia del runtime C (-Wall -Wextra)
    if command -v gcc >/dev/null 2>&1; then
        local tmp_bin
        tmp_bin="$(mktemp /tmp/popupclip-fixit-rt.XXXXXX)"
        if gcc -O2 -Wall -Wextra -Werror -o "$tmp_bin" "$ROOT_DIR/scripts/appimage_runtime.c" 2>/dev/null; then
            ok "Runtime C (appimage_runtime.c) compila con 0 warnings (-Wall -Wextra -Werror)"
        else
            fail "Warnings o errores al compilar scripts/appimage_runtime.c"
        fi
        rm -f "$tmp_bin"
    else
        warn "gcc no disponible; chequeo de appimage_runtime.c omitido"
    fi
}

# ==============================================================================
# PILAR 2: SCA Y DEPENDENCIAS 100% WAYLAND
# ==============================================================================

pillar_2_sca() {
    section "PILAR 2: DEPENDENCIAS DEL SISTEMA Y STACK 100% WAYLAND"

    local missing_bins=()
    for b in python3 wl-copy wl-paste gcc mksquashfs; do
        if ! command -v "$b" >/dev/null 2>&1; then
            missing_bins+=("$b")
        fi
    done
    if [ "${#missing_bins[@]}" -eq 0 ]; then
        ok "Binarios requeridos presentes en PATH (python3, wl-copy, wl-paste, gcc, mksquashfs)"
    else
        fail "Faltan binarios requeridos en PATH: ${missing_bins[*]}"
    fi

    # Verificar bindings GObject Introspection + preload libgtk-layer-shell
    local gi_out
    if gi_out="$(python3 - <<'PY'
import ctypes, sys
try:
    ctypes.CDLL("libgtk-layer-shell.so.0", mode=ctypes.RTLD_GLOBAL)
except OSError as exc:
    print(f"Falta libgtk-layer-shell.so.0: {exc}")
    sys.exit(1)

import gi
missing = []
for ns, ver in (("Gtk", "3.0"), ("Gdk", "3.0"), ("GtkLayerShell", "0.1"), ("Atspi", "2.0")):
    try:
        gi.require_version(ns, ver)
    except Exception as exc:
        missing.append(f"{ns} {ver} ({exc})")

tray_ok = False
for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(ns, "0.1")
        tray_ok = True
        break
    except Exception:
        pass
if not tray_ok:
    missing.append("AyatanaAppIndicator3/AppIndicator3 0.1")

if missing:
    print(", ".join(missing))
    sys.exit(1)
print("Gtk 3.0, Gdk 3.0, GtkLayerShell 0.1, Atspi 2.0, StatusNotifierItem OK")
PY
    )"; then
        ok "Bindings GI 100% Wayland verificados ($gi_out)"
    else
        fail "Faltan dependencias GI/Wayland: $gi_out"
    fi

    # Verificar permisos ejecutables de scripts
    local non_exec=()
    for f in "$ROOT_DIR"/scripts/*.sh "$ROOT_DIR/scripts/appimage-setup"; do
        [ -f "$f" ] || continue
        [ -x "$f" ] || non_exec+=("${f#$ROOT_DIR/}")
    done
    if [ "${#non_exec[@]}" -eq 0 ]; then
        ok "Todos los scripts en scripts/ tienen permiso ejecutable (+x)"
    else
        fail "Scripts sin permiso +x: ${non_exec[*]}"
    fi
}

# ==============================================================================
# PILAR 3: QA, SUITE UNITARIA, PAQUETE APPIMAGE Y PRUEBA WAYLAND EN VIVO
# ==============================================================================

pillar_3_qa() {
    local mode="$1"
    section "PILAR 3: QA, PRUEBAS UNITARIAS, APPIMAGE Y SESIÓN WAYLAND"

    # 3.1 Suite completa de pruebas unitarias
    local test_log
    test_log="$(mktemp /tmp/popupclip-fixit-tests.XXXXXX)"
    if (cd "$ROOT_DIR" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v) >"$test_log" 2>&1; then
        local summary
        summary="$(grep -E '^Ran [0-9]+ tests' "$test_log" | tail -n 1 || true)"
        ok "Suite de pruebas unitarias 100% verde (${summary:-OK})"
    else
        fail "Fallaron pruebas unitarias (últimas líneas: $(tail -n 6 "$test_log" | tr '\n' ' '))"
    fi
    rm -f "$test_log"

    # 3.2 Higiene del repositorio (sin build/, __pycache__/, *.conflict-*)
    local junk_count
    junk_count="$(find "$ROOT_DIR" \( -name "__pycache__" -o -name "*.pyc" -o -name "*.conflict-*" -o -path "$ROOT_DIR/build" \) 2>/dev/null | wc -l)"
    if [ "$junk_count" -eq 0 ]; then
        ok "Repositorio limpio sin build/, __pycache__/ ni *.conflict-*"
    else
        fail "Existen $junk_count artefactos temporales (build/, __pycache__/ o *.conflict-*)"
    fi

    # 3.3 Paquete final AppImage en dist/ (exactamente 1 AppImage + 1 .sha256, checksum y --version)
    local cur_ver arch expected_ai
    cur_ver="$(tr -d '[:space:]' < "$VERSION_FILE")"
    arch="$(uname -m)"
    expected_ai="PopupClip-${cur_ver}-${arch}.AppImage"
    local ai_count sha_count
    ai_count="$(find "$ROOT_DIR/dist" -maxdepth 1 -type f -name "PopupClip-*.AppImage" 2>/dev/null | wc -l)"
    sha_count="$(find "$ROOT_DIR/dist" -maxdepth 1 -type f -name "PopupClip-*.AppImage.sha256" 2>/dev/null | wc -l)"

    if [ "$ai_count" -eq 1 ] && [ "$sha_count" -eq 1 ] && [ -x "$ROOT_DIR/dist/$expected_ai" ] && [ -f "$ROOT_DIR/dist/${expected_ai}.sha256" ]; then
        if (cd "$ROOT_DIR/dist" && sha256sum -c "${expected_ai}.sha256" >/dev/null 2>&1); then
            local ver_out
            ver_out="$("$ROOT_DIR/dist/$expected_ai" --version 2>/dev/null || true)"
            if [[ "$ver_out" == "PopupClip ${cur_ver}"* ]]; then
                ok "AppImage limpio y verificado: dist/${expected_ai} (sha256sum -c OK, --version='${ver_out}')"
            else
                fail "dist/${expected_ai} --version devolvió '${ver_out}' (esperado prefijo 'PopupClip ${cur_ver}')"
            fi
        else
            fail "Falló sha256sum -c en dist/${expected_ai}.sha256"
        fi
    else
        fail "dist/ debe contener únicamente ${expected_ai} y ${expected_ai}.sha256 (hallados: ${ai_count} AppImage, ${sha_count} sha256)"
    fi

    # 3.4 Pruebas Wayland / Hyprland en vivo (solo --full)
    if [ "$mode" != "full" ]; then
        info "Modo --quick: pruebas en vivo de compositor Wayland omitidas"
        return 0
    fi

    if [ -n "${WAYLAND_DISPLAY:-}" ]; then
        ok "Sesión Wayland activa detectada (WAYLAND_DISPLAY=${WAYLAND_DISPLAY})"
    else
        warn "WAYLAND_DISPLAY no definido en este entorno; omitiendo pruebas de compositor en vivo"
        return 0
    fi

    # Verificar accesibilidad Freedesktop org.a11y.Status
    if command -v gdbus >/dev/null 2>&1 && [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
        local a11y_val
        a11y_val="$(gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus \
            --method org.freedesktop.DBus.Properties.Get org.a11y.Status IsEnabled 2>/dev/null || true)"
        if grep -q "true" <<<"$a11y_val"; then
            ok "Accesibilidad Freedesktop AT-SPI2 activa (org.a11y.Status.IsEnabled=true)"
        else
            fail "Accesibilidad Freedesktop AT-SPI2 desactivada (${a11y_val:-sin respuesta})"
        fi
    fi

    # Prueba en vivo en Hyprland si HYPRLAND_INSTANCE_SIGNATURE está presente
    if [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] && command -v hyprctl >/dev/null 2>&1; then
        local live_out
        if live_out="$(python3 - "$ROOT_DIR" <<'PY'
import json, os, socket, subprocess, sys, time
from pathlib import Path

root = Path(sys.argv[1])
sock = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "popupclip.sock"

def is_sock_alive() -> bool:
    if not sock.exists():
        return False
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.5)
        s.connect(str(sock))
        s.close()
        return True
    except OSError:
        return False

started_temp = False
proc = None
try:
    if not is_sock_alive():
        env = os.environ.copy()
        env["PYTHONPATH"] = str(root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "popupclip.main"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        started_temp = True
        for _ in range(40):
            if is_sock_alive():
                break
            time.sleep(0.1)
    if not is_sock_alive():
        print("No se levantó el socket IPC de PopupClip en 4s")
        sys.exit(1)

    # Poner texto de prueba en PRIMARY e invocar --summon
    subprocess.run(["wl-copy", "--primary", "PopupClip Wayland fixit test"], check=True, timeout=3)
    time.sleep(0.15)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run([sys.executable, "-m", "popupclip.main", "--summon"], env=env, check=True, timeout=5)

    # Confirmar capa GtkLayerShell 'popupclip-bar' en hyprctl layers (nivel 3 = OVERLAY)
    found_layer = False
    for _ in range(25):
        out = subprocess.check_output(["hyprctl", "-j", "layers"], text=True, timeout=3)
        data = json.loads(out)
        for mon in data.values():
            overlay = (mon.get("levels") or {}).get("3") or []
            if any(item.get("namespace") == "popupclip-bar" for item in overlay):
                found_layer = True
                break
        if found_layer:
            break
        time.sleep(0.08)

    if not found_layer:
        print("popupclip-bar no apareció en hyprctl layers (level 3 OVERLAY)")
        sys.exit(1)

    # Vaciar PRIMARY y comprobar cierre automático inmediato en Wayland
    subprocess.run(["wl-copy", "--primary", "--clear"], check=True, timeout=3)
    dismissed = False
    for _ in range(25):
        out = subprocess.check_output(["hyprctl", "-j", "layers"], text=True, timeout=3)
        data = json.loads(out)
        still_there = False
        for mon in data.values():
            overlay = (mon.get("levels") or {}).get("3") or []
            if any(item.get("namespace") == "popupclip-bar" for item in overlay):
                still_there = True
                break
        if not still_there:
            dismissed = True
            break
        time.sleep(0.08)

    if not dismissed:
        print("popupclip-bar NO se cerró tras wl-copy --primary --clear")
        sys.exit(1)

    print("Hyprland layer-shell OVERLAY + PRIMARY clear auto-dismiss OK")
finally:
    if started_temp:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        subprocess.run([sys.executable, "-m", "popupclip.main", "--quit"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        if proc is not None:
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
PY
        )"; then
            ok "Prueba en vivo Wayland/Hyprland superada ($live_out)"
        else
            fail "Prueba en vivo Wayland/Hyprland falló: $live_out"
        fi
    fi
}

# ==============================================================================
# PILAR 4: DAST Y HARDENING
# ==============================================================================

pillar_4_dast() {
    local mode="$1"
    section "PILAR 4: DAST Y HARDENING DE SEGURIDAD"

    # 4.1 Sin archivos world-writable (o+w) en el repo
    local ww_count
    ww_count="$(find "$ROOT_DIR" -type f -perm -0002 2>/dev/null | wc -l)"
    if [ "$ww_count" -eq 0 ]; then
        ok "Sin archivos world-writable (o+w) en el repositorio"
    else
        fail "Se detectaron $ww_count archivos world-writable (o+w)"
    fi

    # 4.2 Permisos 600 en config.json si existe
    local cfg_file="${XDG_CONFIG_HOME:-$HOME/.config}/popupclip/config.json"
    if [ -f "$cfg_file" ]; then
        local mode_cfg
        mode_cfg="$(stat -c '%a' "$cfg_file" 2>/dev/null || echo "")"
        if [ "$mode_cfg" = "600" ]; then
            ok "Permisos seguros en config.json (0600)"
        else
            fail "Permisos débiles en $cfg_file ($mode_cfg; esperado 600)"
        fi
    else
        info "config.json aún no creado en este usuario (se creará con 0600)"
    fi

    # 4.3 Permisos y resistencia del socket IPC si hay instancia activa
    local sock_file="${XDG_RUNTIME_DIR:-/tmp}/popupclip.sock"
    if [ -S "$sock_file" ]; then
        local mode_sock
        mode_sock="$(stat -c '%a' "$sock_file" 2>/dev/null || echo "")"
        if [ "$mode_sock" = "600" ] || [ "$mode_sock" = "700" ]; then
            ok "Permisos seguros en socket IPC ($mode_sock)"
        else
            fail "Permisos débiles en $sock_file ($mode_sock; esperado 600)"
        fi

        if [ "$mode" = "full" ]; then
            if python3 - "$sock_file" <<'PY'
import socket, sys
sock_path = sys.argv[1]
# Fuzzing ligero con comandos malformados/oversized: la instancia debe ignorarlos sin crashear
for payload in (b"", b"\x00\xff\xfe", b"UNKNOWN_CMD_" + b"A" * 4096):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.0)
    s.connect(sock_path)
    s.sendall(payload)
    s.close()
# Confirmar que el socket sigue vivo tras el fuzzing
s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s2.settimeout(1.0)
s2.connect(sock_path)
s2.close()
PY
            then
                ok "DAST socket IPC: resiste payloads malformados/oversized sin caída"
            else
                fail "DAST socket IPC: error o caída ante payloads malformados"
            fi
        fi
    else
        info "Sin instancia activa en $sock_file; DAST de socket en vivo omitido"
    fi
}

# ==============================================================================
# PILAR 5: REGRESIONES APRENDIDAS (fixit_rules.json)
# ==============================================================================

pillar_5_learned_rules() {
    section "PILAR 5: REGRESIONES APRENDIDAS (scripts/fixit_rules.json)"

    if [ ! -f "$RULES_FILE" ]; then
        fail "Falta $RULES_FILE"
        return 1
    fi

    local line status msg
    while IFS=$'\t' read -r status msg; do
        case "$status" in
            PASS) ok "$msg" ;;
            WARN) warn "$msg" ;;
            FAIL) fail "$msg" ;;
            *)    info "$msg" ;;
        esac
    done < <(python3 - "$ROOT_DIR" "$RULES_FILE" <<'PY'
import json, os, re, subprocess, sys
from pathlib import Path

root = Path(sys.argv[1])
rules_path = Path(sys.argv[2])
data = json.loads(rules_path.read_text(encoding="utf-8"))
rules = data.get("rules", [])

def iter_files(rel_path: str, excludes: list[str]) -> list[Path]:
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return []
    excl_set = {e.strip("/") for e in excludes}
    if target.is_file():
        return [target]
    if target.is_dir():
        out = []
        for p in sorted(target.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(root))
            if any(rel == ex or rel.startswith(ex + "/") for ex in excl_set):
                continue
            if p.suffix in {".py", ".sh", ".xml", ".json", ".md", ".c", ".desktop", ""}:
                out.append(p)
        return out
    return []

for r in rules:
    rid = r.get("id", "unknown")
    cat = r.get("category", "general")
    rtype = r.get("type", "note")
    desc = r.get("description", "")
    label = f"[{cat}/{rid}] {desc}"

    if rtype == "note":
        print(f"PASS\t{label} (lección)")
        continue
    if rtype == "file_exists":
        if (root / r["path"]).exists():
            print(f"PASS\t{label}")
        else:
            print(f"FAIL\t{label} (falta {r['path']})")
        continue
    if rtype == "file_absent":
        if not (root / r["path"]).exists():
            print(f"PASS\t{label}")
        else:
            print(f"FAIL\t{label} (existe {r['path']})")
        continue
    if rtype in {"regex_present", "regex_absent"}:
        rx = re.compile(r["pattern"], re.MULTILINE)
        files = iter_files(r["path"], r.get("exclude_paths", []))
        if not files:
            print(f"FAIL\t{label} (ruta vacía: {r['path']})")
            continue
        hits = []
        for f in files:
            try:
                txt = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if rx.search(txt):
                hits.append(str(f.relative_to(root)))
        if rtype == "regex_present":
            if hits:
                print(f"PASS\t{label}")
            else:
                print(f"FAIL\t{label} (no encontrado en {r['path']})")
        else:
            if not hits:
                print(f"PASS\t{label}")
            else:
                print(f"FAIL\t{label} (hallado en {', '.join(hits[:3])})")
        continue
    if rtype == "unittest_case":
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        res = subprocess.run(
            [sys.executable, "-m", "unittest", r["test"]],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode == 0:
            print(f"PASS\t{label}")
        else:
            tail = (res.stderr or res.stdout).strip().splitlines()[-1:] or ["error"]
            print(f"FAIL\t{label} ({tail[0]})")
        continue
    print(f"WARN\t{label} (tipo desconocido: {rtype})")
PY
    )
}

run_audit() {
    local mode="$1"
    PASS=0
    WARN=0
    FAIL=0
    printf "%sPopupClip fixit.sh — Auditoría (%s)%s\n" "$C_CYAN" "$mode" "$C_RESET"
    pillar_1_sast
    pillar_2_sca
    pillar_3_qa "$mode"
    pillar_4_dast "$mode"
    pillar_5_learned_rules
    printf "\n%s============================================================%s\n" "$C_BLUE" "$C_RESET"
    printf "  RESUMEN FIXIT (%s): %sPASS=%d%s  %sWARN=%d%s  %sFAIL=%d%s\n" \
        "$mode" "$C_GREEN" "$PASS" "$C_RESET" "$C_YELLOW" "$WARN" "$C_RESET" "$C_RED" "$FAIL" "$C_RESET"
    printf "%s============================================================%s\n" "$C_BLUE" "$C_RESET"
    [ "$FAIL" -eq 0 ]
}

# ==============================================================================
# DISPATCH PRINCIPAL
# ==============================================================================

MODE="${1:---quick}"
case "$MODE" in
    --quick)
        run_audit "quick"
        ;;
    --full)
        run_audit "full"
        ;;
    --repair)
        run_repair
        ;;
    --auto)
        if run_audit "full"; then
            exit 0
        fi
        for attempt in 1 2; do
            printf "\n%s==> Convergencia --auto (intento %d/2): ejecutando --repair y re-auditando...%s\n" "$C_YELLOW" "$attempt" "$C_RESET"
            run_repair
            if run_audit "full"; then
                exit 0
            fi
        done
        exit 1
        ;;
    --list-rules)
        cmd_list_rules
        ;;
    --learn)
        shift
        cmd_learn "$@"
        ;;
    -h|--help)
        usage
        ;;
    *)
        echo "Opción desconocida: $MODE" >&2
        usage >&2
        exit 2
        ;;
esac

# ==============================================================================
# LECCIONES APRENDIDAS (actualizado automáticamente por ./scripts/fixit.sh --learn)
# ==============================================================================
# [2026-12-26] (architecture/standalone-no-gnome-extensions) PopupClip es 100% standalone y no puede invocar gnome-extensions.
# [2026-12-26] (security/clean-appimage-env) Limpiar variables AppImage al lanzar apps hijas y herramientas del sistema.
# [2026-12-31] (lifecycle/wayland-primary-clear-detection) wl-paste --primary --watch no dispara al vaciar PRIMARY; verificar con has_wl_primary_selection().
# [2026-12-31] (lifecycle/wayland-active-window-id-tracking) Rastrear ID único de ventana activa para distinguir múltiples instancias de la misma app.
# [2027-01-01] (wayland/wayland-force-gdk-backend) PopupClip 2.0 es 100% Wayland nativo (GDK_BACKEND=wayland + GtkLayerShell, sin X11/XWayland).
# END_LECCIONES_APRENDIDAS
