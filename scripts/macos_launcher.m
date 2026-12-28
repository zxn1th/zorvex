/* Keep a real, signed Zorvex process responsible for the Python workspace.
 * Replacing this process with exec would make macOS attribute microphone
 * requests to the system Python interpreter, whose signature we do not own.
 */
#import <Foundation/Foundation.h>
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static volatile sig_atomic_t child_pid = 0;
static volatile sig_atomic_t stop_signal = 0;

static void forward_signal(int signal_number) {
    int saved_errno = errno;
    stop_signal = signal_number;
    if (child_pid > 0) {
        kill((pid_t)child_pid, signal_number);
    }
    errno = saved_errno;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        NSDictionary *info = [[NSBundle mainBundle] infoDictionary];
        NSString *root = info[@"ZorvexSourceRoot"];
        NSString *python = info[@"ZorvexPython"];
        if (![root isKindOfClass:[NSString class]] || ![root isAbsolutePath]
                || ![python isKindOfClass:[NSString class]] || ![python isAbsolutePath]) {
            fprintf(stderr, "Zorvex's application metadata is incomplete. Recreate the Desktop shortcut.\n");
            return 1;
        }
        NSString *script = [root stringByAppendingPathComponent:@"scripts/launch_zorvex.py"];
        if (chdir(root.fileSystemRepresentation) != 0) {
            fprintf(stderr, "Zorvex's source folder is unavailable: %s\n", strerror(errno));
            return 1;
        }
        NSString *path = [NSString stringWithFormat:@"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:%s",
                          getenv("PATH") ?: ""];
        setenv("PATH", path.UTF8String, 1);
        char host_pid[32];
        snprintf(host_pid, sizeof(host_pid), "%d", getpid());
        setenv("ZORVEX_NATIVE_HOST_PID", host_pid, 1);
        setenv("ZORVEX_NATIVE_HOST_BUNDLE", [NSBundle mainBundle].bundlePath.fileSystemRepresentation, 1);

        char **child_argv = calloc((size_t)argc + 2, sizeof(char *));
        if (child_argv == NULL) {
            return 1;
        }
        child_argv[0] = (char *)python.fileSystemRepresentation;
        child_argv[1] = (char *)script.fileSystemRepresentation;
        for (int index = 1; index < argc; index++) {
            child_argv[index + 1] = argv[index];
        }
        struct sigaction action = {0};
        action.sa_handler = forward_signal;
        sigemptyset(&action.sa_mask);
        sigaction(SIGTERM, &action, NULL);
        sigaction(SIGINT, &action, NULL);
        sigaction(SIGHUP, &action, NULL);

        posix_spawnattr_t attributes;
        if (posix_spawnattr_init(&attributes) != 0) {
            free(child_argv);
            return 1;
        }
        sigset_t defaults;
        sigemptyset(&defaults);
        sigaddset(&defaults, SIGTERM);
        sigaddset(&defaults, SIGINT);
        sigaddset(&defaults, SIGHUP);
        posix_spawnattr_setsigdefault(&attributes, &defaults);
        posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSIGDEF);
        pid_t spawned_pid = 0;
        int error = posix_spawn(&spawned_pid, child_argv[0], NULL, &attributes,
                                child_argv, environ);
        posix_spawnattr_destroy(&attributes);
        free(child_argv);
        if (error != 0) {
            fprintf(stderr, "Zorvex could not start its Python environment: %s\n", strerror(error));
            return 1;
        }
        child_pid = spawned_pid;
        if (stop_signal != 0) {
            kill(spawned_pid, (int)stop_signal);
        }
        int status = 0;
        while (waitpid(spawned_pid, &status, 0) < 0) {
            if (errno != EINTR) {
                return 1;
            }
        }
        child_pid = 0;
        if (WIFEXITED(status)) {
            return WEXITSTATUS(status);
        }
        return WIFSIGNALED(status) ? 128 + WTERMSIG(status) : 1;
    }
}
