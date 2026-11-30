# The agent demo

Dailies exposes the footage to any agent over MCP (`python3 -m dailies mcp`, brief B16): `find_footage`, `clip_details`, `cut_reel`, `footage_stats`. The demo gives Muse Code, running on Muse Ember, one sentence and those four tools, and lets it make the reel on its own.

## Setup (once)

The agent works in its own folder, `/Volumes/NINJVP/_dailies_agent` (a tiny git repository, because Muse Code reads project MCP servers from `<repository root>/.mcp.json`). The entry was written with:

```bash
cd /Volumes/NINJVP/_dailies_agent && git init -q && muse mcp add dailies --project --env-var MODEL_API_KEY -e PYTHONPATH=$HOME/Projects/dailies -- python3 -m dailies mcp --work /Volumes/NINJVP/_dailies_rehearsal --allowance 0.05
```

To point the agent at the real archive after the recorded run, change `--work` in `.mcp.json` to `/Volumes/NINJVP/_dailies`.

The launcher was later moved to a script (`/Volumes/NINJVP/_dailies_agent/dailies-mcp.sh`) that reads the key from the env file itself. For the Nov 30 demo it runs `python3 -m dailies mcp --work /Volumes/NINJVP/_dailies_demo --allowance 0.05 --lut <the owner's S-Log3 LUT>`, so the agent sees only the demo set and its cuts come out graded. The request, what the agent did and what it cost are in the README; the trajectory is `trace/muse/AGENT-kitchen.trajectory.json`.

`--allowance 0.05` is a hard limit on what the agent can spend through the tools in one session: the MCP server sets its governor's cap to "spent so far + 5 cents". Muse Code's own model calls are billed to the same key and are counted afterwards from its session log (`tools/muse_usage.py`), so the run also sets `--max-model-steps`.

## Run

```bash
set -a; . ~/.config/ghostai/meta-api.env; set +a; export META_API_KEY="$MODEL_API_KEY"
cd /Volumes/NINJVP/_dailies_agent
SID=$(uuidgen | tr A-Z a-z)
muse exec --model muse-ember-1.0 --reasoning-effort medium --max-model-steps 30 --workspace "$PWD" --trust-workspace \
  --json --approval-mode never --approval-judge off --disable-web-tools --disable-reminders \
  --disable-request-user-input --no-foreign-personal-context --session-id "$SID" \
  "<the request>" > ~/Projects/dailies/trace/muse/AGENT-$SID.jsonl
muse export --session "$SID" --out ~/Projects/dailies/trace/muse/AGENT.trajectory.json
```

Then, from the repository: `python3 tools/muse_usage.py` and the import command in `docs/RUN.md` step 3, so both the agent's own tokens and its tool spend land in the main ledger.

The request used for the rehearsal and its result are in `docs/review/rehearsal.md`.
