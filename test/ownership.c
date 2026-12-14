/* Exercise the production stop loop with deterministic kernel responses, never
 * real PIDs. */
#define main helper_main
#define kill counted_kill
#define waitpid injected_wait
#define posix_spawn simulated_spawn
#include "../native/lookout.c"
#undef main
static int calls, signals;
static const char *scenario;
int simulated_spawn(pid_t *restrict pid, const char *restrict program,
                    const posix_spawn_file_actions_t *a,
                    const posix_spawnattr_t *attrs, char *const argv[restrict],
                    char *const env[restrict]) {
  (void)program;
  (void)a;
  (void)attrs;
  (void)argv;
  (void)env;
  *pid = 1234;
  return 0;
}
pid_t injected_wait(pid_t pid, int *status, int flags) {
  if (pid != 1234 || flags != WNOHANG)
    abort();
  if (++calls == 1)
    return 0; /* control pipe EOF now requests stop */
  if (!strcmp(scenario, "lost")) {
    errno = ECHILD;
    return -1;
  }
  if (!strcmp(scenario, "owned") && calls == 2)
    return 0;
  *status = 0;
  return pid;
}
int counted_kill(pid_t pid, int sig) {
  if (pid != 1234 || sig != SIGTERM)
    abort();
  signals++;
  return 0;
}
int main(int argc, char **argv) {
  if (argc != 2)
    return 2;
  scenario = argv[1];
  int rc = run(argv + 1);
  return !(signals == (!strcmp(scenario, "owned") ? 1 : 0) &&
           rc == (!strcmp(scenario, "lost") ? 1 : 0));
}
