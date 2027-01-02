/* grow MODE MAX_MB PROGRESS_FILE [PAUSE_AT_MB]: takes memory and writes how far it got (MB). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#define NAP(ms) Sleep(ms)
#else
#include <unistd.h>
#define NAP(ms) usleep((ms) * 1000)
#endif
int main(int argc, char **argv) {
    size_t piece = !strcmp(argv[1], "small") ? 4096 : !strcmp(argv[1], "medium") ? 65536 : 8 << 20;
    long most = atol(argv[2]), pause_at = argc > 4 ? atol(argv[4]) : -1;
    FILE *out = fopen(argv[3], "wb");
    size_t total = 0, next = 0;
    while ((long)(total >> 20) < most) {
        char *volatile p = malloc(piece);  /* volatile: clang removes it otherwise */
        if (!p) { fseek(out, 0, SEEK_SET); fprintf(out, "%ld refused   ", (long)(total >> 20)); fclose(out); return 3; }
        for (size_t i = 0; i < piece; i += 4096) ((volatile char *)p)[i] = 1;
        total += piece;
        if (total >= next) {
            fseek(out, 0, SEEK_SET); fprintf(out, "%ld running   ", (long)(total >> 20)); fflush(out);
            next = total + (4 << 20);
        }
        if (pause_at >= 0 && (long)(total >> 20) >= pause_at) { NAP(1500); pause_at = -1; }
    }
    fseek(out, 0, SEEK_SET); fprintf(out, "%ld unlimited ", (long)(total >> 20)); fclose(out);
    return 0;
}
