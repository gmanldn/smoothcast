/* Ubuntu packages only: start a packaged link launcher in its own user namespace (#10498).
 *
 *     link-namespace http|peer TOOL ARGS...
 *     link-namespace http|peer isolation-test JSON
 *
 * Installed root:root 4755. Root is needed for one thing: creating a namespace that root
 * owns, so the caller can neither join nor trace it. It maps the caller's own user and
 * group, gives up root for good, and runs the packaged launcher. Every failure is a refusal.
 * Any local user can call it. It limits what runs while the namespace has capabilities, the
 * launcher accepts only the app's own calls, and its inner sandbox confines the tool.
 * See docs/LINK_SANDBOX.md.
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
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef SCRIPTS
#define SCRIPTS "/usr/lib/smoothcast/_internal/sandbox/scripts"
#endif
#ifndef SLOTS
#define SLOTS "/run/smoothcast-link"
#endif
#define MAX_RUNS 32 /* at once, for one user */
#define PYTHON "/usr/bin/python3"

static const char *const TOOLS[] = {"/usr/bin/aria2c", "/usr/bin/curl", "/usr/bin/ffprobe",
                                    "/usr/lib/smoothcast/yt-dlp"};

static void refuse(const char *why) {
    fprintf(stderr, "link-namespace: refused: %s\n", why);
    _exit(2);
}

/* SmoothCast's own files and the system programs started by name before the tool is confined. A
 * launcher reports a missing program itself; one that exists must be protected. Not checked:
 * Python's standard library and shared libraries, which belong to the system as the kernel does.
 * Python starts with -S, so it runs no .pth, sitecustomize or usercustomize file at all. */
static const char *const PARTS[] = {SCRIPTS "/link_sandbox_bwrap.py", SCRIPTS "/../src/link_egress.py",
                                    SCRIPTS "/../src/task_runtime.py"};
static const char *const PROGRAMS[] = {"bwrap", "unshare", "slirp4netns", "nft", "ip"};
static const char *const FOLDERS[] = {"/usr/bin/", "/usr/sbin/"};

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

static int trusted_target(const char *path) {
    char real[PATH_MAX];
    return realpath(path, real) && trusted(real);
}

static int trusted_parts(void) {
    char path[64];
    size_t i, f;
    for (i = 0; i < sizeof(PARTS) / sizeof(*PARTS); i++) {
        struct stat info;
        if (lstat(PARTS[i], &info) != 0 || !S_ISREG(info.st_mode) || !trusted_target(PARTS[i])) return 0;
    }
    for (i = 0; i < sizeof(PROGRAMS) / sizeof(*PROGRAMS); i++)
        for (f = 0; f < sizeof(FOLDERS) / sizeof(*FOLDERS); f++) {
            snprintf(path, sizeof(path), "%s%s", FOLDERS[f], PROGRAMS[i]);
            if (access(path, F_OK) != 0 ? errno != ENOENT : !trusted_target(path)) return 0;
        }
    return 1;
}

/* One of this user's places, held by an open lock until the launcher ends, however it ends. */
static void take_place(uid_t uid) {
    char name[48];
    struct stat info;
    int n, place, folder;
    if (mkdir(SLOTS, 0700) != 0 && errno != EEXIST) refuse("cannot count the runs");
    folder = open(SLOTS, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (folder < 0 || fstat(folder, &info) != 0 || info.st_uid != geteuid() || (info.st_mode & 077))
        refuse("cannot count the runs");
    for (n = 0; n < MAX_RUNS; n++) {
        snprintf(name, sizeof(name), "%lu.%d", (unsigned long)uid, n);
        place = openat(folder, name, O_RDONLY | O_CREAT | O_NOFOLLOW, 0600);
        if (place < 0) refuse("cannot count the runs");
        if (flock(place, LOCK_EX | LOCK_NB) == 0) {
            close(folder);
            return;
        }
        if (errno != EWOULDBLOCK) refuse("cannot count the runs");
        close(place);
    }
    refuse("too many at once");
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
    char python[PATH_MAX], start[PATH_MAX], home[PATH_MAX + 8], **command;
    char *env[] = {"PATH=/usr/bin:/bin", "LC_ALL=C.UTF-8", home, NULL};
    uid_t uid = getuid();
    gid_t gid = getgid();
    struct passwd *account;
    sigset_t none;
    size_t i;
    int n, test;

    if (clearenv() != 0) _exit(2);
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
    test = !strcmp(argv[2], "isolation-test");
    if (test && argc != 4) refuse("the isolation test takes one argument");
    if (test) tool = SCRIPTS "/link_isolation_test.py";
    if (!tool) refuse("unknown tool");
    if (uid == 0) refuse("run it as an ordinary user");
    /* A traced start and no_new_privs both end here: the kernel then ignores the setuid bit. */
    if (geteuid() != 0) refuse("not started with the installed file's own rights");
    if (getegid() != gid) refuse("unexpected group");
    if (!reads("/proc/self/uid_map", "0 0 4294967295")) refuse("already inside another namespace");
    if (!trusted(python) || !trusted(script) || !trusted(tool) || !trusted_parts())
        refuse("a program file is not protected");
    take_place(uid);

    enter(uid, gid);

    /* Nothing with capabilities starts in a folder of the caller's; the launcher gets its name. */
    if (!getcwd(start, sizeof(start)) || start[0] != '/') refuse("no starting folder");
    if (chdir("/") != 0) refuse("cannot leave the starting folder");

    account = getpwuid(uid); /* after giving up root: this can load system name-service code */
    if (!account || account->pw_dir[0] != '/' || strlen(account->pw_dir) >= PATH_MAX) refuse("no home folder");
    snprintf(home, sizeof(home), "HOME=%s", account->pw_dir);
    command = calloc((size_t)argc + 6, sizeof(*command));
    if (!command) refuse("out of memory");
    command[0] = python;
    command[1] = "-EsBS";
    command[2] = (char *)script;
    command[3] = "--staging";
    command[4] = start;
    n = 5;
    if (test) {
        command[n++] = python;
        command[n++] = "-I";
    }
    command[n++] = (char *)tool;
    memcpy(command + n, argv + 3, (size_t)(argc - 3) * sizeof(*command));
    execve(python, command, env);
    refuse("cannot start the launcher");
}
