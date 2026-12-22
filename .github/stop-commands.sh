# Sourced first by every workflow step that runs psephos's code (Corey, 2026-12-21).
#
# The runner reads a line of a step's output as a workflow command when it opens with
# `::` after leading whitespace, and its legacy parser when the line holds `##[` anywhere.
# Server text psephos prints reaches such lines past any escape: a CourtListener case name
# opening a log line, a feed's reason phrase holding a carriage return, libsql's error
# quoting Turso's reply. `::stop-commands::TOKEN` turns every command off, both forms,
# until the step prints `::TOKEN::`. The token is sixteen random bytes, fresh each run, so
# no server can know it. psephos emits no workflow command of its own and writes its
# outputs to GITHUB_ENV and GITHUB_OUTPUT, which the stop leaves alone.
#
# ONE STREAM. The runner reads a step's stdout and stderr on separate readers and raises
# each batch's stderr lines first, so a stderr line written just before the step exits
# could reach it after the stdout resume. `exec 2>&1` puts the step's stderr on its stdout
# before anything else, so the step writes one stream in write order and its resume is
# the last line the runner reads (Corey, 2026-12-21). A command's own redirection still
# goes where it says.
#
# The EXIT trap prints the token on every exit the step makes itself, an error exit
# under -e included. A cancel or a timeout is the runner signalling bash alone (SIGINT,
# then SIGTERM, then a kill), while the step's children can still be writing to its pipes
# for the five seconds the runner keeps reading them. Resuming then would hand those lines
# to the runner live, and it buys nothing: the runner builds each step a fresh command
# state, so a stop never outlives its step (Corey, 2026-12-21, on the review's reading of
# actions/runner's ProcessInvoker and Handler). So on SIGINT or SIGTERM the step leaves
# without resuming.
#
# tests/test_workflow_stop_commands.py finds this file sourced first on every run step of
# the workflows that calls psephos, and runs it.
exec 2>&1
psephos_stop="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
echo "::stop-commands::${psephos_stop}"
trap 'echo "::${psephos_stop}::"' EXIT
trap 'trap - EXIT; exit 130' INT
trap 'trap - EXIT; exit 143' TERM
