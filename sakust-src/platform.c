/* Windows-only glue for operations the Sakust standard library does not expose.
 * All analysis lives in .sak modules. Buffers passed by Sakust are borrowed.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bcrypt.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <math.h>
#include <limits.h>
#pragma comment(lib, "bcrypt.lib")

static bool attributes(const char *s, size_t len, WIN32_FILE_ATTRIBUTE_DATA *attr) {
    if (!s || !len || len > INT_MAX) return false;
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, (int)len, NULL, 0);
    if (n < 1 || n > 32767) return false;
    wchar_t *path = calloc((size_t)n + 1, sizeof(*path));
    if (!path) return false;
    bool ok = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, (int)len, path, n) == n &&
              GetFileAttributesExW(path, GetFileExInfoStandard, attr) && !(attr->dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY);
    free(path);
    return ok;
}

int64_t sakust_ffi_file_metric(const char *s, size_t len, int64_t which) {
    WIN32_FILE_ATTRIBUTE_DATA a;
    if (!attributes(s, len, &a)) return -1;
    ULARGE_INTEGER value;
    value.LowPart = which ? a.ftLastWriteTime.dwLowDateTime : a.nFileSizeLow;
    value.HighPart = which ? a.ftLastWriteTime.dwHighDateTime : a.nFileSizeHigh;
    return value.QuadPart > INT64_MAX ? -1 : (int64_t)value.QuadPart;
}

double sakust_ffi_logarithm2(double x) { return log2(x); }

/* One sequential digest at a time per native worker thread. */
static __declspec(thread) BCRYPT_ALG_HANDLE alg;
static __declspec(thread) BCRYPT_HASH_HANDLE hash;
static __declspec(thread) unsigned char digest[32];

void sakust_ffi_digest_close(void) {
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    hash = NULL;
    alg = NULL;
}

bool sakust_ffi_digest_start(void) {
    sakust_ffi_digest_close();
    if (BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, NULL, 0) < 0 ||
        BCryptCreateHash(alg, &hash, NULL, 0, NULL, 0, 0) < 0) {
        sakust_ffi_digest_close();
        return false;
    }
    return true;
}

bool sakust_ffi_digest_feed(const uint8_t *data, size_t n) {
    return hash && n <= ULONG_MAX && (!n || BCryptHashData(hash, (PUCHAR)data, (ULONG)n, 0) >= 0);
}

bool sakust_ffi_digest_finish(void) {
    return hash && BCryptFinishHash(hash, digest, sizeof(digest), 0) >= 0;
}

int64_t sakust_ffi_digest_at(int64_t i) { return (i >= 0 && i < 32) ? digest[i] : -1; }
