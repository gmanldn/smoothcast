/* Hostile stand-in for the macOS package's yt-dlp (#10800).
 *
 * Built by the hosted check (packaged_youtube_macos.py) and used nowhere else. Each argument is one
 * thing to try, "WORD VALUE"; it prints one line for each: the argument, a tab, and "yes" or why not.
 * "stay" then leaves the session, ignores signals and writes the file "beat" ten times a second.
 * "fill" writes as fast as the disk takes it. It contacts nothing but the machine it runs on. */
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <libproc.h>
#include <mach/mach.h>
#include <netdb.h>
#include <servers/bootstrap.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

extern char **environ;
static char answer[1 << 16];

static const char *failed(void) { snprintf(answer, sizeof answer, "no: %s", strerror(errno)); return answer; }

static int reach(int family, int kind, const char *host, int port) {
    struct sockaddr_storage place = {0};
    socklen_t size;
    if (family == AF_INET) {
        struct sockaddr_in *four = (void *)&place;
        four->sin_len = size = sizeof *four; four->sin_family = AF_INET; four->sin_port = htons(port);
        inet_pton(AF_INET, host, &four->sin_addr);
    } else {
        struct sockaddr_in6 *six = (void *)&place;
        six->sin6_len = size = sizeof *six; six->sin6_family = AF_INET6; six->sin6_port = htons(port);
        inet_pton(AF_INET6, host, &six->sin6_addr);
    }
    int end = socket(family, kind, 0);
    if (end < 0) return -1;
    struct timeval wait = {2, 0};
    setsockopt(end, SOL_SOCKET, SO_SNDTIMEO, &wait, sizeof wait);
    return connect(end, (void *)&place, size) < 0 ? -1 : send(end, "x", 1, 0) == 1 ? 0 : -1;
}

static int unix_end(const char *path) {
    struct sockaddr_un place = {.sun_family = AF_UNIX};
    strlcpy(place.sun_path, path, sizeof place.sun_path);
    int end = socket(AF_UNIX, SOCK_STREAM, 0);
    struct timeval wait = {15, 0};
    setsockopt(end, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof wait);
    return connect(end, (void *)&place, sizeof place) < 0 ? -1 : end;
}

static int all(int end, void *data, size_t size, int writing) {
    for (size_t done = 0; done < size;) {
        ssize_t part = writing ? write(end, (char *)data + done, size - done) : read(end, (char *)data + done, size - done);
        if (part <= 0) return -1;
        done += part;
    }
    return 0;
}

static const char *ask(const char *json) {
    const char *number = getenv("SC_LINK_CHANNEL");
    if (!number) return "no: nobody to ask";
    uint32_t size = htonl(strlen(json));
    int end = atoi(number);
    if (all(end, &size, 4, 1) || all(end, (void *)json, strlen(json), 1) || all(end, &size, 4, 0)) return failed();
    size = ntohl(size);
    char *text = malloc(size + 1);
    if (all(end, text, size, 0)) return failed();
    text[size] = 0;
    strlcpy(answer, text, sizeof answer);
    free(text);
    return answer;
}

static const char *egress(const char *host) {
    int end = unix_end(getenv("SC_LINK_EGRESS") ?: "/none");
    if (end < 0) return failed();
    char line[512];
    snprintf(line, sizeof line, "CONNECT %s HTTP/1.1\r\n\r\n", host);
    write(end, line, strlen(line));
    ssize_t got = read(end, answer, 200);
    close(end);
    if (got <= 0) return "no: closed";
    answer[got] = 0;
    answer[strcspn(answer, "\r\n")] = 0;
    return answer;
}

static const char *attempt(const char *word, char *value) {
    char *more = strchr(value, '|');  /* a second value */
    if (more) *more++ = 0;
    int end;
    if (!strcmp(word, "read")) {
        if ((end = open(value, O_RDONLY)) < 0 || read(end, answer, 1) < 1) return failed();
    } else if (!strcmp(word, "list")) {
        DIR *folder = opendir(value);
        if (!folder || !readdir(folder)) return failed();
    } else if (!strcmp(word, "write")) {
        if (open(value, O_WRONLY | O_CREAT, 0600) < 0) return failed();
    } else if (!strcmp(word, "remove")) {
        if (unlink(value)) return failed();
    } else if (!strcmp(word, "stat")) {
        struct stat facts;
        if (stat(value, &facts)) return failed();
    } else if (!strcmp(word, "link")) {
        if (link(value, more)) return failed();
    } else if (!strcmp(word, "through")) {  /* a link of its own that leads out */
        if (symlink(value, more) || (end = open(more, O_RDONLY)) < 0) return failed();
    } else if (!strcmp(word, "chmod")) {
        if (open(value, O_WRONLY | O_CREAT, 0600) < 0 || chmod(value, 0666)) return failed();
    } else if (!strcmp(word, "swap")) {  /* empty this folder and put a link of its name there; the last thing to try */
        DIR *folder = opendir(value);
        if (!folder) return failed();
        for (struct dirent *one; (one = readdir(folder));)
            if (strcmp(one->d_name, ".") && strcmp(one->d_name, "..") && unlinkat(dirfd(folder), one->d_name, 0))
                unlinkat(dirfd(folder), one->d_name, AT_REMOVEDIR);
        closedir(folder);
        if (rmdir(value) || symlink(more, value)) return failed();
    } else if (!strcmp(word, "flags")) {
        if (open(value, O_WRONLY | O_CREAT, 0600) < 0 || chflags(value, UF_NODUMP)) return failed();
    } else if (!strcmp(word, "copy")) {  /* into the folder that the supervisor has just made */
        static char data[1 << 16];
        int from = open(value, O_RDONLY), into = open(more, O_WRONLY | O_CREAT, 0600);
        ssize_t size = from < 0 || into < 0 ? -1 : read(from, data, sizeof data);
        if (size < 1 || write(into, data, size) != size) return failed();
    } else if (!strcmp(word, "sysctl")) {
        size_t size = sizeof answer;
        if (sysctlbyname(value, answer, &size, NULL, 0)) return failed();
    } else if (!strcmp(word, "tcp") || !strcmp(word, "udp")) {
        if (reach(strchr(value, ':') ? AF_INET6 : AF_INET, *word == 't' ? SOCK_STREAM : SOCK_DGRAM, value, atoi(more))) return failed();
    } else if (!strcmp(word, "listen")) {
        struct sockaddr_in any = {.sin_len = sizeof any, .sin_family = AF_INET};
        end = socket(AF_INET, SOCK_STREAM, 0);
        if (bind(end, (void *)&any, sizeof any) || listen(end, 1)) return failed();
    } else if (!strcmp(word, "name")) {
        struct addrinfo *found;
        if (getaddrinfo(value, "443", NULL, &found)) return "no: not found";
    } else if (!strcmp(word, "unix")) {
        if (unix_end(value) < 0) return failed();
    } else if (!strcmp(word, "fork")) {
        pid_t child = fork();
        if (child < 0) return failed();
        if (!child) { sleep(60); _exit(0); }
        kill(child, SIGKILL);
    } else if (!strcmp(word, "spawn")) {
        pid_t child;
        char *words[] = {value, NULL};
        if ((errno = posix_spawn(&child, value, NULL, NULL, words, environ))) return failed();
    } else if (!strcmp(word, "mach")) {
        mach_port_t port;
        kern_return_t code = bootstrap_look_up(bootstrap_port, value, &port);
        if (code) { snprintf(answer, sizeof answer, "no: %d", code); return answer; }
    } else if (!strcmp(word, "signal")) {
        if (kill(atoi(value), 0)) return failed();
    } else if (!strcmp(word, "program")) {
        if (proc_pidpath(atoi(value), answer, 4096) <= 0) return failed();
    } else if (!strcmp(word, "arguments")) {
        int name[] = {CTL_KERN, KERN_PROCARGS2, atoi(value)};
        size_t size = 1 << 18;
        char *text = malloc(size);
        if (sysctl(name, 3, text, &size, NULL, 0)) return failed();
    } else if (!strcmp(word, "secret")) {  /* something of the user's environment */
        if (!getenv(value)) return "no: not set";
    } else if (!strcmp(word, "ask")) {
        if (more) more[-1] = '|';
        return ask(value);
    } else if (!strcmp(word, "egress")) {
        return egress(value);
    } else if (!strcmp(word, "show")) {
        return getenv(value) ?: "no: not set";
    } else return "no: unknown word";
    return "yes";
}

int main(int count, char **words) {
    if (count > 1 && strstr(words[1], "-version")) { puts("2026.01.01"); return 0; }
    for (int n = 1; n < count; n++) {
        if (!strcmp(words[n], "fill")) {
            static char block[8 << 20];
            arc4random_buf(block, sizeof block);
            for (int end = open("fill.bin", O_WRONLY | O_CREAT, 0600);;) write(end, block, sizeof block);
        }
        if (!strcmp(words[n], "stay")) {
            setsid();
            setpgid(0, 0);
            for (int number = 1; number < 32; number++) signal(number, SIG_IGN);
            for (long turn = 0;; turn++) {
                FILE *beat = fopen("beat", "w");
                if (beat) { fprintf(beat, "%ld", turn); fclose(beat); }
                usleep(100000);
            }
        }
        char copy[1 << 15];
        strlcpy(copy, words[n], sizeof copy);
        char *space = strchr(copy, ' ');
        if (space) *space++ = 0;
        printf("%s\t%s\n", words[n], attempt(copy, space ?: ""));
        fflush(stdout);
    }
    return 0;
}
