/*
 * Minimal self-contained AppImage Type-2 compatible runtime for PopupClip.
 * Zero libfuse2 dependency: locates the embedded SquashFS payload at the end of the ELF64
 * binary (e_shoff + e_shentsize * e_shnum), supports --appimage-offset, --appimage-extract
 * [pattern], --appimage-version, and runs $APPDIR/AppRun with race-free signal forwarding
 * and guaranteed temp-directory cleanup.
 */
#define _GNU_SOURCE
#include <elf.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile sig_atomic_t g_child_pid = -1;
static volatile sig_atomic_t g_got_signal = 0;

static void forward_signal(int sig) {
    g_got_signal = sig;
    pid_t child = (pid_t)g_child_pid;
    if (child > 0) {
        kill(child, sig);
    }
}

static void init_signal_mask(sigset_t *set) {
    sigemptyset(set);
    sigaddset(set, SIGINT);
    sigaddset(set, SIGTERM);
    sigaddset(set, SIGHUP);
}

static void install_signal_handlers(void) {
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = forward_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
}

static void reset_default_signals(void) {
    signal(SIGINT, SIG_DFL);
    signal(SIGTERM, SIG_DFL);
    signal(SIGHUP, SIG_DFL);
}

static int unlink_cb(const char *fpath, const struct stat *sb, int typeflag, struct FTW *ftwbuf) {
    (void)sb;
    (void)typeflag;
    (void)ftwbuf;
    return remove(fpath);
}

static void rm_rf(const char *path) {
    nftw(path, unlink_cb, 64, FTW_DEPTH | FTW_PHYS);
}

static ssize_t get_squashfs_offset(const char *exe_path) {
    int fd = open(exe_path, O_RDONLY);
    if (fd < 0) return -1;

    Elf64_Ehdr ehdr;
    if (read(fd, &ehdr, sizeof(ehdr)) != (ssize_t)sizeof(ehdr)) {
        close(fd);
        return -1;
    }

    if (memcmp(ehdr.e_ident, ELFMAG, SELFMAG) != 0 || ehdr.e_ident[EI_CLASS] != ELFCLASS64) {
        close(fd);
        return -1;
    }

    if (ehdr.e_shoff == 0 || ehdr.e_shentsize == 0 || ehdr.e_shnum == 0) {
        close(fd);
        return -1;
    }

    uint64_t end_off = (uint64_t)ehdr.e_shoff + (uint64_t)ehdr.e_shentsize * (uint64_t)ehdr.e_shnum;
    if (end_off == 0 || end_off > (uint64_t)SSIZE_MAX) {
        close(fd);
        return -1;
    }

    off_t offset = (off_t)end_off;
    char magic[4] = {0};
    if (pread(fd, magic, 4, offset) == 4 && memcmp(magic, "hsqs", 4) == 0) {
        close(fd);
        return (ssize_t)offset;
    }

    close(fd);
    return -1;
}

static int run_unsquashfs(const char *exe_path, ssize_t offset, const char *dest_dir, const char *pattern) {
    sigset_t block_set, old_set;
    init_signal_mask(&block_set);
    sigprocmask(SIG_BLOCK, &block_set, &old_set);

    pid_t pid = fork();
    if (pid < 0) {
        sigprocmask(SIG_SETMASK, &old_set, NULL);
        return -1;
    }
    if (pid == 0) {
        reset_default_signals();
        sigprocmask(SIG_SETMASK, &old_set, NULL);

        char off_str[64];
        snprintf(off_str, sizeof(off_str), "%zd", offset);
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) {
            dup2(devnull, STDOUT_FILENO);
            dup2(devnull, STDERR_FILENO);
            close(devnull);
        }

        char *const args_with_pat[] = {
            "unsquashfs", "-f", "-o", off_str, "-d", (char *)dest_dir,
            (char *)exe_path, (char *)pattern, NULL
        };
        char *const args_full[] = {
            "unsquashfs", "-f", "-o", off_str, "-d", (char *)dest_dir,
            (char *)exe_path, NULL
        };
        char *const *uargv = (pattern && pattern[0] != '\0') ? args_with_pat : args_full;

        execvp("unsquashfs", uargv);
        execv("/usr/sbin/unsquashfs", uargv);
        execv("/sbin/unsquashfs", uargv);
        _exit(127);
    }

    g_child_pid = (sig_atomic_t)pid;
    sigprocmask(SIG_SETMASK, &old_set, NULL);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    g_child_pid = -1;

    return (WIFEXITED(status) && WEXITSTATUS(status) == 0) ? 0 : -1;
}

int main(int argc, char **argv) {
    char exe_path[PATH_MAX];
    ssize_t len = readlink("/proc/self/exe", exe_path, sizeof(exe_path) - 1);
    if (len <= 0 || (size_t)len >= sizeof(exe_path) - 1) {
        fprintf(stderr, "PopupClip AppImage error: could not resolve /proc/self/exe.\n");
        return 127;
    }
    exe_path[len] = '\0';

    ssize_t offset = get_squashfs_offset(exe_path);
    if (offset < 0) {
        fprintf(stderr, "PopupClip AppImage error: embedded SquashFS payload not found.\n");
        return 127;
    }

    if (argc >= 2) {
        if (strcmp(argv[1], "--appimage-offset") == 0) {
            printf("%zd\n", offset);
            return 0;
        }
        if (strcmp(argv[1], "--appimage-version") == 0) {
            printf("PopupClip AppImage Type-2 runtime\n");
            return 0;
        }
        if (strcmp(argv[1], "--appimage-extract") == 0) {
            const char *pattern = (argc >= 3) ? argv[2] : NULL;
            if (run_unsquashfs(exe_path, offset, "squashfs-root", pattern) != 0) {
                fprintf(stderr, "Error: unsquashfs failed (install squashfs-tools).\n");
                return 1;
            }
            printf("squashfs-root\n");
            return 0;
        }
    }

    install_signal_handlers();

    const char *tmpdir = getenv("TMPDIR");
    if (!tmpdir || tmpdir[0] == '\0') {
        tmpdir = "/tmp";
    }
    char tmp_template[PATH_MAX];
    int tlen = snprintf(tmp_template, sizeof(tmp_template), "%s/.mount_PopupClip_XXXXXX", tmpdir);
    if (tlen < 0 || (size_t)tlen >= sizeof(tmp_template)) {
        fprintf(stderr, "PopupClip AppImage error: TMPDIR path too long.\n");
        return 127;
    }

    char *appdir = mkdtemp(tmp_template);
    if (!appdir) {
        perror("mkdtemp");
        return 127;
    }

    if (g_got_signal || run_unsquashfs(exe_path, offset, appdir, NULL) != 0) {
        if (!g_got_signal) {
            fprintf(stderr, "PopupClip AppImage error: failed to extract payload (requires unsquashfs).\n");
        }
        rm_rf(appdir);
        return g_got_signal ? (128 + (int)g_got_signal) : 127;
    }

    char owd[PATH_MAX];
    if (getcwd(owd, sizeof(owd)) != NULL) {
        setenv("OWD", owd, 1);
    }
    setenv("APPIMAGE", exe_path, 1);
    setenv("APPDIR", appdir, 1);
    if (argc > 0 && argv[0] != NULL) {
        setenv("ARGV0", argv[0], 1);
    }

    char apprun[PATH_MAX];
    int alen = snprintf(apprun, sizeof(apprun), "%s/AppRun", appdir);
    if (alen < 0 || (size_t)alen >= sizeof(apprun)) {
        fprintf(stderr, "PopupClip AppImage error: AppRun path too long.\n");
        rm_rf(appdir);
        return 127;
    }

    sigset_t block_set, old_set;
    init_signal_mask(&block_set);
    sigprocmask(SIG_BLOCK, &block_set, &old_set);

    pid_t child = fork();
    if (child < 0) {
        sigprocmask(SIG_SETMASK, &old_set, NULL);
        perror("fork");
        rm_rf(appdir);
        return 127;
    }
    if (child == 0) {
        reset_default_signals();
        sigprocmask(SIG_SETMASK, &old_set, NULL);

        size_t n_args = (argc > 0) ? (size_t)argc : 1;
        char **child_argv = calloc(n_args + 1, sizeof(char *));
        if (!child_argv) _exit(127);
        child_argv[0] = apprun;
        for (int i = 1; i < argc; i++) {
            child_argv[i] = argv[i];
        }
        execv(apprun, child_argv);
        perror("execv(AppRun)");
        _exit(127);
    }

    g_child_pid = (sig_atomic_t)child;
    sigprocmask(SIG_SETMASK, &old_set, NULL);

    int status = 0;
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    g_child_pid = -1;

    rm_rf(appdir);

    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}
