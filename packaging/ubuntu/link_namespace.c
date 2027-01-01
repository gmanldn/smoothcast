/* Ubuntu packages only: start a packaged link launcher in its own user namespace (#10498).
 *
 *     link-namespace http|peer TOOL ARGS...
 *
 * Installed root:root 4755. Root is needed for one thing: creating a namespace that root
 * owns, so the caller can neither join nor trace it. It maps the caller's own user and
 * group, gives up root for good, and runs the packaged launcher. Every failure is a refusal.
 * Any local user can call it; what it accepts is the boundary. See docs/LINK_SANDBOX.md.
 */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pwd.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef SCRIPTS
#define SCRIPTS "/usr/lib/smoothcast/_internal/sandbox/scripts"
#endif
#define PYTHON "/usr/bin/python3"

static const char *const TOOLS[] = {"/usr/bin/aria2c", "/usr/bin/curl", "/usr/bin/ffprobe"};

static void refuse(const char *why) {
    fprintf(stderr, "link-namespace: refused: %s\n", why);
    _exit(2);
}

/* Root-owned and writable by root only, as is every folder above it. No links. */
static int trusted(const char *path) {
    char part[PATH_MAX];
    struct stat info;
    size_t length = strlen(path);
    if (path[0] != '/' || length >= sizeof(part)) return 0;
    memcpy(part, path, length + 1);
    if (lstat(part, &info) != 0 || !S_ISREG(info.st_mode)) return 0;
    for (;;) {
        char *slash;
        if (info.st_uid != 0 || (info.st_mode & 022)) return 0;
        if (!part[1]) return 1;
        slash = strrchr(part, '/');
        slash[slash == part] = '\0';
        if (lstat(part, &info) != 0 || !S_ISDIR(info.st_mode)) return 0;
    }
}

static int reads(const char *path, const char *wanted) {
    char text[128], got[128];
    unsigned long a, b, c;
    ssize_t size;
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    size = read(fd, text, sizeof(text) - 1);
    close(fd);
    if (size <= 0) return 0;
    text[size] = '\0';
    if (sscanf(text, "%lu %lu %lu", &a, &b, &c) != 3) return 0;
    snprintf(got, sizeof(got), "%lu %lu %lu", a, b, c);
    return strcmp(got, wanted) == 0;
}

static int put(int process, const char *name, const char *text) {
    size_t length = strlen(text);
    int fd = openat(process, name, O_WRONLY | O_CLOEXEC);
    int ok = fd >= 0 && write(fd, text, length) == (ssize_t)length;
    if (fd >= 0 && close(fd) != 0) ok = 0;
    return ok;
}

/* The namespace is created while still root; a short-lived child maps one user into it. */
static void enter(uid_t uid, gid_t gid) {
    char users[64], groups[64], go = 0;
    int ready[2], status = -1, process;
    uid_t r, e, s;
    gid_t gr, ge, gs;
    pid_t child;
    snprintf(users, sizeof(users), "0 %lu 1", (unsigned long)uid);
    snprintf(groups, sizeof(groups), "0 %lu 1", (unsigned long)gid);
    /* Held open, so the child cannot reach another process that reuses this number. */
    process = open("/proc/self", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (process < 0 || pipe2(ready, O_CLOEXEC) != 0) refuse("cannot prepare the namespace");
    child = fork();
    if (child < 0) refuse("cannot prepare the namespace");
    if (child == 0) {
        close(ready[1]);
        _exit(read(ready[0], &go, 1) == 1 && put(process, "setgroups", "deny")
              && put(process, "uid_map", users) && put(process, "gid_map", groups) ? 0 : 1);
    }
    close(ready[0]);
    if (unshare(CLONE_NEWUSER) != 0) refuse("cannot create the namespace");
    if (write(ready[1], "1", 1) != 1) refuse("cannot map the user");
    close(ready[1]);
    close(process);
    if (waitpid(child, &status, 0) != child || status != 0) refuse("cannot map the user");
    if (setresgid(0, 0, 0) != 0 || setresuid(0, 0, 0) != 0) refuse("cannot give up root");
    /* Trust what the kernel reports, not the return values. An unmapped ID never reads as 0. */
    if (getresuid(&r, &e, &s) != 0 || r || e || s || getresgid(&gr, &ge, &gs) != 0 || gr || ge || gs
        || !reads("/proc/self/uid_map", users) || !reads("/proc/self/gid_map", groups))
        refuse("root was not given up");
}

int main(int argc, char **argv) {
    const char *script, *tool = NULL;
    char python[PATH_MAX], home[PATH_MAX + 8], **command;
    char *env[] = {"PATH=/usr/bin:/bin", "LC_ALL=C.UTF-8", home, NULL};
    uid_t uid = getuid();
    gid_t gid = getgid();
    struct passwd *account;
    sigset_t none;
    size_t i;
    int n;

    for (n = 0; n < 3; n++)
        if (fcntl(n, F_GETFD) < 0) _exit(2);
    if (close_range(3, ~0U, 0) != 0) refuse("cannot close inherited files");
    for (n = 1; n < NSIG; n++) signal(n, SIG_DFL);
    if (sigemptyset(&none) != 0 || sigprocmask(SIG_SETMASK, &none, NULL) != 0) refuse("cannot reset signals");
    umask(077);

    if (argc < 3) refuse("usage: link-namespace http|peer TOOL ARGS...");
    if (!strcmp(argv[1], "http")) script = SCRIPTS "/link_sandbox_bwrap.py";
    else if (!strcmp(argv[1], "peer")) script = SCRIPTS "/link_sandbox_peer.py";
    else refuse("unknown mode");
    if (!realpath(PYTHON, python) || strncmp(python, PYTHON, strlen(PYTHON))) refuse("no system Python");
    for (i = 0; i < sizeof(TOOLS) / sizeof(*TOOLS); i++)
        if (!strcmp(argv[2], TOOLS[i])) tool = TOOLS[i];
    if (!strcmp(argv[2], PYTHON) || !strcmp(argv[2], python)) tool = python; /* the isolation test */
    if (!tool) refuse("unknown tool");
    if (uid == 0) refuse("run it as an ordinary user");
    /* A traced start and no_new_privs both end here: the kernel then ignores the setuid bit. */
    if (geteuid() != 0) refuse("not started with the installed file's own rights");
    if (getegid() != gid) refuse("unexpected group");
    if (!reads("/proc/self/uid_map", "0 0 4294967295")) refuse("already inside another namespace");
    if (!trusted(python) || !trusted(script) || !trusted(tool)) refuse("a program file is not protected");

    enter(uid, gid);

    account = getpwuid(uid); /* after giving up root: this can load system name-service code */
    if (!account || account->pw_dir[0] != '/' || strlen(account->pw_dir) >= PATH_MAX) refuse("no home folder");
    snprintf(home, sizeof(home), "HOME=%s", account->pw_dir);
    command = calloc((size_t)argc + 3, sizeof(*command));
    if (!command) refuse("out of memory");
    command[0] = python;
    command[1] = "-EsB";
    command[2] = (char *)script;
    command[3] = (char *)tool;
    memcpy(command + 4, argv + 3, (size_t)(argc - 3) * sizeof(*command));
    execve(python, command, env);
    refuse("cannot start the launcher");
}
