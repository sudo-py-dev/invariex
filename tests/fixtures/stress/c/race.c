#include <pthread.h>

/* A known data race: two threads increment n with no lock. */
int n;
void *work(void *a) { for (int i = 0; i < 1000; i++) n++; return 0; }
int main(void) {
    pthread_t t;
    pthread_create(&t, 0, work, 0);
    for (int i = 0; i < 1000; i++) n++;
    pthread_join(t, 0);
    return 0;
}
