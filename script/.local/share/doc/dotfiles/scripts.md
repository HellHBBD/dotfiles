# Personal Scripts

`~/.local/bin` contains direct user commands. Private helpers are installed
under `~/.local/libexec/dotfiles` and must not be added to `PATH`.

## guard-run

`guard-run` runs foreground commands in a low-priority systemd user service
from the current directory. Each invocation detects CPU affinity, total and
available RAM, swap, and active cgroup v2 ancestor limits for both the caller
and the destination `app.slice`. The same script adapts when switching computers.
It requires Python 3, cgroup v2, and a reachable systemd user manager.

```sh
guard-run -- makepkg -si
guard-run -- yay -S webkit2gtk
guard-run --jobs 4 --memory-max 10G -- cargo build --release
guard-run --memory-per-job 3G -- cargo build --release
guard-run --show-limits
guard-run --memory-per-job 3G --show-limits
guard-run -- CFLAGS='-O2 -pipe' DEBUG=1 cargo build
guard-run -- timeout --signal=TERM --kill-after=10s 120s cargo build
```

Automatic defaults favor CPU throughput while budgeting parallel jobs by memory:

- CPU quota: 90% of effective CPU capacity. For 24 unrestricted logical CPUs,
  this is `2160%`, approximately 21.6 CPUs of total execution time.
- Memory maximum: the smaller of 75% of effective total RAM and available RAM
  minus a 2 GiB reserve. Active ancestor `memory.max` and `memory.high` values
  reduce the effective total and available budget using `memory.current`.
- Memory high watermark: 80% of the selected memory maximum.
- Jobs: the smallest of CPU affinity count, whole CPUs allowed by the selected
  quota, and the selected high watermark divided by `--memory-per-job` (default
  `2G`), rounded down, with a minimum of one job. The per-job value is an
  estimate, not an individual process limit.
- Swap maximum: the smallest of 25% of total swap, 2 GiB, and the remaining
  system/cgroup swap budget. No swap means zero. Zram is not added to RAM.
- Fixed scheduling defaults: `--nice 10`, `--cpu-weight 25`, `--io-weight 50`.

Explicit command-line values override automatic defaults. For example, setting
`--memory-max 10G` also recalculates the automatic high watermark and jobs;
setting `--jobs` explicitly bypasses the parallelism estimate. Memory sizes
accept bytes or binary units such as `512M`, `2G`, and `1.5GiB`. Memory limits
must satisfy `0 < memory-high <= memory-max`; swap can be zero. Automatic
calculation stops if less than 1 MiB would remain after the 2 GiB reserve.
`--show-limits` reports detected resources, resolved limits and whether each
value is automatic, a fixed default, or a CLI override; it runs no command.

Budgets are startup snapshots, not continuously adjusted reservations shared
across concurrent invocations. Jobs are exported through `MAKEFLAGS`,
`CMAKE_BUILD_PARALLEL_LEVEL`, `CARGO_BUILD_JOBS`, and `NINJAFLAGS`; build tools
must honor those variables. CPU and memory limits apply to the service's whole
process tree. `OOMPolicy=kill` terminates the service on an out-of-memory event.
Timeouts remain the caller's responsibility.

After `--`, leading `NAME=VALUE` arguments are passed only to that command;
the first non-assignment argument starts the command. These assignments can
also override the exported build variables. Options must appear before `--`.
Commands using pipes, redirections, or `&&` must be passed through a shell:

```sh
guard-run -- bash -c 'make && ./test.sh | tee result.log'
```

Running `guard-run` without arguments displays help. Use `guard-run --help` for
all override options.

## Manual Notes

The retired `cheat_sheet.sh` contained these privileged fail2ban examples:

```sh
sudo fail2ban-client status sshd
sudo fail2ban-client set sshd unbanip 192.168.1.100
sudo fail2ban-client reload sshd
```
