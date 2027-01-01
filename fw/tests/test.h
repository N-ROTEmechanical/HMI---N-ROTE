#ifndef NR_TEST_H
#define NR_TEST_H
#include <stdio.h>
#include <stdlib.h>
extern int test_failures, test_checks;
#define CHECK(cond) do { ++test_checks; if (!(cond)) { ++test_failures; \
    fprintf(stderr, "%s:%d: CHECK(%s) selhal\n", __FILE__, __LINE__, #cond); } } while (0)
#define CHECK_EQ(a, b) do { long long _a = (long long)(a), _b = (long long)(b); ++test_checks; \
    if (_a != _b) { ++test_failures; fprintf(stderr, "%s:%d: %s == %lld, čekáno %s == %lld\n", \
    __FILE__, __LINE__, #a, _a, #b, _b); } } while (0)
#endif
