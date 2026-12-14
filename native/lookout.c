/* macOS helper. fd 0: control (EOF or byte = stop); 1/2: data; 3: private
 * status. */
#define _DARWIN_C_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
extern char **environ;
static long long now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return 1000LL * t.tv_sec + t.tv_nsec / 1000000;
}
static int stopping(int ms) {
  struct pollfd p = {0, POLLIN, 0};
  int n = poll(&p, 1, ms);
  return n < 0 ? errno != EINTR : n > 0;
}
static int fail(const char *s) {
  dprintf(3, "ERROR %s %d\n", s, errno);
  return 1;
}
static int run(char **argv) {
  struct sigaction sa = {0};
  sa.sa_handler = SIG_DFL;
  sigemptyset(&sa.sa_mask);
  if (sigaction(SIGCHLD, &sa, NULL) < 0)
    return fail("sigaction");
  posix_spawn_file_actions_t a;
  int e = posix_spawn_file_actions_init(&a);
  if (e) {
    errno = e;
    return fail("actions");
  }
  if (!(e = posix_spawn_file_actions_addopen(&a, 0, "/dev/null", O_RDONLY, 0)))
    e = posix_spawn_file_actions_addclose(&a, 3);
  pid_t pid;
  if (!e)
    e = posix_spawn(&pid, argv[0], &a, NULL, argv, environ);
  posix_spawn_file_actions_destroy(&a);
  if (e) {
    errno = e;
    return fail("spawn");
  }
  signal(SIGPIPE,
         SIG_IGN); /* only after spawning: target keeps its own disposition */
  dprintf(3, "READY\n");
  int phase = 0, request = 0;
  long long until = 0;
  for (;;) {
    int status;
    pid_t w = waitpid(pid, &status, WNOHANG);
    if (w == pid) {
      if (WIFEXITED(status))
        dprintf(3, "EXIT %d %d\n", WEXITSTATUS(status), phase);
      else if (WIFSIGNALED(status))
        dprintf(3, "SIGNAL %d %d\n", WTERMSIG(status), phase);
      else
        return fail("unknown_status");
      return 0;
    }
    if (w < 0) {
      if (errno == EINTR)
        continue;
      return fail("ownership_unknown");
    }
    /* Sole parent and reaper; a child exiting between wait and kill is not
     * reaped. */
    if (request && (!phase || (phase == 1 && now() >= until))) {
      int sig = phase ? SIGKILL : SIGTERM;
      if (kill(pid, sig) < 0 && errno != ESRCH)
        return fail("signal_refused");
      phase++;
      until = now() + 2000;
    }
    if (request)
      poll(NULL, 0, 20);
    else
      request = stopping(20);
  }
}
/* Walk under a pinned cwd directory. Never follow a symlink or block on a FIFO.
 */
static int open_source(const char *name) {
  if (!*name || *name == '/') {
    errno = EINVAL;
    return -1;
  }
  char *path = strdup(name), *cur = path, *part;
  int fd = open(".", O_DIRECTORY | O_RDONLY | O_CLOEXEC);
  if (!path) {
    if (fd >= 0)
      close(fd);
    return -1;
  }
  while (fd >= 0 && (part = strsep(&cur, "/")) != NULL) {
    if (!*part || !strcmp(part, "..") || !strcmp(part, ".")) {
      close(fd);
      fd = -1;
      errno = EINVAL;
      break;
    }
    int next = openat(fd, part,
                      O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC |
                          (cur ? O_DIRECTORY : 0));
    int err = errno;
    close(fd);
    fd = next;
    errno = err;
  }
  free(path);
  return fd;
}
static int watch(const char *name) {
  int fd = open_source(name);
  struct stat initial, cur;
  if (fd < 0 || fstat(fd, &initial) < 0 || !S_ISREG(initial.st_mode))
    return fail("not_regular_file");
  off_t pos = lseek(fd, 0, SEEK_END);
  if (pos < 0)
    return fail("seek");
  dprintf(3, "READY %lld\n", (long long)pos);
  char buf[32768];
  while (!stopping(0)) {
    ssize_t n = read(fd, buf, sizeof(buf));
    if (n < 0) {
      if (errno == EINTR)
        continue;
      return fail("read");
    }
    if (n) {
      pos += n;
      ssize_t i = 0;
      while (i < n) {
        ssize_t w = write(1, buf + i, n - i);
        if (w < 0) {
          if (errno == EINTR)
            continue;
          return fail("stream");
        }
        i += w;
      }
      continue;
    }
    int newer = open_source(name);
    int changed = newer < 0 || fstat(newer, &cur) < 0 ||
                  cur.st_dev != initial.st_dev ||
                  cur.st_ino != initial.st_ino || cur.st_size < pos;
    if (newer >= 0)
      close(newer);
    if (changed) {
      dprintf(3, "CHANGED\n");
      return 0;
    }
    if (stopping(100))
      break;
  }
  dprintf(3, "CLOSED\n");
  return 0;
}
int main(int argc, char **argv) {
  if (argc < 3)
    return 2;
  /* fd 4 pins the session directory; don't re-resolve a mutable cwd pathname.
   */
  if (fchdir(4) < 0)
    return fail("cwd");
  close(4);
  /* Ignore broken pipes only in supervisor; do not change target SIGPIPE
   * disposition. */
  struct sigaction ign = {0};
  ign.sa_handler = SIG_IGN;
  sigemptyset(&ign.sa_mask);
  if (!strcmp(argv[1], "run")) {
    return run(argv + 2);
  }
  sigaction(SIGPIPE, &ign, NULL);
  return !strcmp(argv[1], "watch") ? watch(argv[2]) : 2;
}
