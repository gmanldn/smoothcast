/* The real helper source with one system call made to fail, chosen by FAULT (#10498).
 * Never packaged. With -DUNPRIVILEGED it also pretends to be setuid root and that the
 * caller's own test files belong to root, so the rest runs for real without any rights. */
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

/* The helper clears its environment first, so the choice is read before main runs. */
static char chosen[64], strange[4096];
__attribute__((constructor)) static void choose(void) {
    const char *name = getenv("FAULT"), *path = getenv("STRANGER");
    if (name) strncpy(chosen, name, sizeof(chosen) - 1);
    if (path) strncpy(strange, path, sizeof(strange) - 1);
}
static int fault(const char *name) { return !strcmp(chosen, name); }
#define FAIL(name) if (fault(name)) { errno = EPERM; return -1; }
static int t_close_range(unsigned a, unsigned b, int c) { FAIL("close_range") return close_range(a, b, c); }
static int t_sigprocmask(int a, const sigset_t *b, sigset_t *c) { FAIL("sigprocmask") return sigprocmask(a, b, c); }
static int t_pipe2(int *a, int b) { FAIL("pipe2") return pipe2(a, b); }
static pid_t t_fork(void) { FAIL("fork") return fork(); }
static int t_unshare(int a) { FAIL("unshare") if (fault("unshare-lie")) return 0; return unshare(a); }
static int t_openat(int a, const char *b, int c, ...) {
    FAIL(b)
    if (c & O_CREAT) { FAIL("slot") return openat(a, b, c, 0600); }
    return openat(a, b, c);
}
static int t_mkdir(const char *a, mode_t b) { FAIL("mkdir") return mkdir(a, b); }
static int t_flock(int a, int b) { FAIL("flock") return flock(a, b); }
static int t_chdir(const char *a) { FAIL("chdir") return chdir(a); }
static int t_clearenv(void) { FAIL("clearenv") return clearenv(); }
static pid_t t_waitpid(pid_t a, int *b, int c) { FAIL("waitpid") return waitpid(a, b, c); }
static int t_setresgid(gid_t a, gid_t b, gid_t c) { FAIL("setresgid") if (fault("setresgid-lie")) return 0; return setresgid(a, b, c); }
static int t_setresuid(uid_t a, uid_t b, uid_t c) { FAIL("setresuid") if (fault("setresuid-lie")) return 0; return setresuid(a, b, c); }
static int t_getresuid(uid_t *a, uid_t *b, uid_t *c) { FAIL("getresuid") return getresuid(a, b, c); }
static int t_execve(const char *a, char *const *b, char *const *c) { FAIL("execve") return execve(a, b, c); }
#define close_range t_close_range
#define sigprocmask t_sigprocmask
#define pipe2 t_pipe2
#define fork t_fork
#define unshare t_unshare
#define openat t_openat
#define mkdir t_mkdir
#define flock t_flock
#define chdir t_chdir
#define clearenv t_clearenv
#define waitpid t_waitpid
#define setresgid t_setresgid
#define setresuid t_setresuid
#define getresuid t_getresuid
#define execve t_execve

#ifdef UNPRIVILEGED
static uid_t t_geteuid(void) { return 0; }
static int t_fstat(int fd, struct stat *info) {
    int result = fstat(fd, info);
    if (info->st_uid == getuid()) info->st_uid = 0;
    return result;
}
#define fstat t_fstat
/* Above TEST_ROOT (such as /tmp) is not under test; inside it the real modes and links count. */
static int t_lstat(const char *path, struct stat *info) {
    int result = lstat(path, info);
    if (strcmp(strange, path)) info->st_uid = 0;
    if (strncmp(path, TEST_ROOT, strlen(TEST_ROOT))) info->st_mode &= ~022u;
    return result;
}
#define geteuid t_geteuid
#define lstat t_lstat
#endif

#include "../../packaging/ubuntu/link_namespace.c"
