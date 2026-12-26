/*
 * Minimal self-contained AppImage Type-2 compatible runtime for PopupClip.
 * Zero libfuse2 dependency: locates the embedded SquashFS payload at the end of the ELF64
 * binary (e_shoff + e_shentsize * e_shnum), supports --appimage-offset, --appimage-extract,
 * --appimage-version, and runs $APPDIR/AppRun cleanly with signal forwarding and cleanup.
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

static pid_t g_child_pid = -1;

static void forward_signal(int sig) {
    if (g_child_pid > 0) {
        kill(g_child_pid, sig);
    }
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

    off_t offset = (off_t)ehdr.e_shoff + (off_t)ehdr.e_shentsize * (off_t)ehdr.e_shnum;
    char magic[4] = {0};
    if (pread(fd, magic, 4, offset) == 4 && memcmp(magic, "hsqs", 4) == 0) {
        close(fd);
        return (ssize_t)offset;
    }

    close(fd);
    return -1;
}

static int run_unsquashfs(const char *exe_path, ssize_t offset, const char *dest_dir) {
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        char off_str[64];
        snprintf(off_str, sizeof(off_str), "%zd", offset);
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) {
            dup2(devnull, STDOUT_FILENO);
            dup2(devnull, STDERR_FILENO);
            close(devnull);
        }
        execlp("unsquashfs", "unsquashfs", "-f", "-o", off_str, "-d", dest_dir, exe_path, (char *)NULL);
        _exit(127);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    return (WIFEXITED(status) && WEXITSTATUS(status) == 0) ? 0 : -1;
}

int main(int argc, char **argv) {
    char exe_path[PATH_MAX];
    ssize_t len = readlink("/proc/self/exe", exe_path, sizeof(exe_path) - 1);
    if (len < 0) {
        perror("readlink(/proc/self/exe)");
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
            if (run_unsquashfs(exe_path, offset, "squashfs-root") != 0) {
                fprintf(stderr, "Error: unsquashfs failed (install squashfs-tools).\n");
                return 1;
            }
            printf("squashfs-root\n");
            return 0;
        }
    }

    char tmp_template[] = "/tmp/.mount_PopupClip_XXXXXX";
    char *appdir = mkdtemp(tmp_template);
    if (!appdir) {
        perror("mkdtemp");
        return 127;
    }

    if (run_unsquashfs(exe_path, offset, appdir) != 0) {
        fprintf(stderr, "PopupClip AppImage error: failed to extract payload (requires unsquashfs).\n");
        rm_rf(appdir);
        return 127;
    }

    setenv("APPIMAGE", exe_path, 1);
    setenv("APPDIR", appdir, 1);
    setenv("ARGV0", argv[0], 1);

    char apprun[PATH_MAX];
    snprintf(apprun, sizeof(apprun), "%s/AppRun", appdir);

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = forward_signal;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    pid_t child = fork();
    if (child < 0) {
        perror("fork");
        rm_rf(appdir);
        return 127;
    }
    if (child == 0) {
        char **child_argv = calloc((size_t)argc + 1, sizeof(char *));
        if (!child_argv) _exit(127);
        child_argv[0] = apprun;
        for (int i = 1; i < argc; i++) {
            child_argv[i] = argv[i];
        }
        execv(apprun, child_argv);
        perror("execv(AppRun)");
        _exit(127);
    }

    g_child_pid = child;
    int status = 0;
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    g_child_pid = -1;

    rm_rf(appdir);

    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}
