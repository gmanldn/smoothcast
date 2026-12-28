/* Linux-only least-privilege listener provider.
 * Install as root-owned, non-writable, with CAP_NET_BIND_SERVICE only.
 * Never setuid root. Accept exactly one assigned RFC1918 IPv4 address
 * and a connected Unix datagram descriptor inherited from the caller.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <ifaddrs.h>
#include <limits.h>
#include <net/if.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int private_address(struct in_addr ip) {
    uint32_t host = ntohl(ip.s_addr);
    return (host & 0xff000000u) == 0x0a000000u ||
           (host & 0xfff00000u) == 0xac100000u ||
           (host & 0xffff0000u) == 0xc0a80000u;
}

static int assigned_address(struct in_addr ip) {
    struct ifaddrs *all = NULL, *it;
    int found = 0;
    if (getifaddrs(&all) != 0) return 0;
    for (it = all; it; it = it->ifa_next) {
        if (it->ifa_addr && it->ifa_addr->sa_family == AF_INET &&
            (it->ifa_flags & IFF_UP) && !(it->ifa_flags & IFF_LOOPBACK) &&
            ((struct sockaddr_in *)it->ifa_addr)->sin_addr.s_addr == ip.s_addr) {
            found = 1;
            break;
        }
    }
    freeifaddrs(all);
    return found;
}

static int channel_fd(const char *text) {
    char *end;
    long value;
    int type;
    socklen_t length = sizeof(type);
    struct sockaddr_storage peer;
    socklen_t peer_length = sizeof(peer);
    if (!*text || strspn(text, "0123456789") != strlen(text)) return -1;
    errno = 0;
    value = strtol(text, &end, 10);
    if (errno || *end || value < 3 || value > INT_MAX) return -1;
    if (getsockopt((int)value, SOL_SOCKET, SO_TYPE, &type, &length) != 0 ||
        type != SOCK_DGRAM ||
        getpeername((int)value, (struct sockaddr *)&peer, &peer_length) != 0 ||
        peer.ss_family != AF_UNIX) return -1;
    return (int)value;
}

static int send_listener(int channel, int listener) {
    char marker = 'S';
    struct iovec io = { .iov_base = &marker, .iov_len = 1 };
    union {
        struct cmsghdr alignment;
        unsigned char bytes[CMSG_SPACE(sizeof(int))];
    } control;
    struct msghdr message = {0};
    memset(&control, 0, sizeof(control));
    message.msg_iov = &io;
    message.msg_iovlen = 1;
    message.msg_control = control.bytes;
    message.msg_controllen = sizeof(control.bytes);
    struct cmsghdr *header = CMSG_FIRSTHDR(&message);
    header->cmsg_level = SOL_SOCKET;
    header->cmsg_type = SCM_RIGHTS;
    header->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(header), &listener, sizeof(listener));
    return sendmsg(channel, &message, MSG_NOSIGNAL | MSG_DONTWAIT) == 1;
}

int main(int argc, char **argv) {
    struct sockaddr_in address = { .sin_family = AF_INET, .sin_port = htons(80) };
    int channel, listener, yes = 1, ok;
    if ((argc != 3 && argc != 4) ||
        inet_pton(AF_INET, argv[1], &address.sin_addr) != 1 ||
        !private_address(address.sin_addr) || !assigned_address(address.sin_addr) ||
        (channel = channel_fd(argv[2])) < 0) return 2;
    if (argc == 4) {
        char *end;
        long port;
        if (!*argv[3] || strspn(argv[3], "0123456789") != strlen(argv[3])) return 2;
        errno = 0;
        port = strtol(argv[3], &end, 10);
        if (errno || *end || (port != 80 && (port < 666 || port > 675))) return 2;
        address.sin_port = htons((uint16_t)port);
    }
    listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (listener < 0) return 3;
    ok = setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes)) == 0 &&
         bind(listener, (struct sockaddr *)&address, sizeof(address)) == 0 &&
         listen(listener, 8) == 0 && send_listener(channel, listener);
    close(listener);
    return ok ? 0 : 3;
}
