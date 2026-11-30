"""MCP server over stdio: the owner's footage as tools for any agent."""

from __future__ import annotations

import json
import os
import sys

from dailies import ask as ask_mod
from dailies import cut as cut_mod
from dailies import search as search_mod
from dailies import db
from dailies.governor import Governor
from dailies.meta import MetaClient

_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
_DEFAULT_VERSION = "2025-06-18"


def _clock(seconds) -> str:
    try:
        total = int(float(seconds or 0.0))
    except (TypeError, ValueError):
        total = 0
    if total < 0:
        total = 0
    if total >= 3600:
        h = total // 3600
        rem = total % 3600
        return f"{h}:{rem // 60:02d}:{rem % 60:02d}"
    return "%02d:%02d" % (total // 60, total % 60)


def _tool_error(reason: str) -> dict:
    text = str(reason)
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": {"error": text},
        "isError": True,
    }


def _tool_ok(text: str, content: dict) -> dict:
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": content,
        "isError": False,
    }


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool))


class McpServer:
    def __init__(self, work: str, *, client=None, cap_usd: float = 9.0, allowance_usd: float = 0.05):
        self.work = work
        self.cap_usd = float(cap_usd)
        self.allowance_usd = float(allowance_usd)
        self.governor = Governor(work, float(cap_usd))
        self.start_spent = float(self.governor.spent())
        self.governor.cap_usd = min(float(cap_usd), self.start_spent + float(allowance_usd))
        self._client = client

    def close(self) -> None:
        try:
            self.governor.close()
        except Exception:
            pass

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        self._client = MetaClient()
        return self._client

    # -- protocol -------------------------------------------------------
    def handle(self, message: dict) -> dict | None:
        if not isinstance(message, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        if "id" not in message:
            return None
        msg_id = message.get("id")
        method = message.get("method")
        if method == "initialize":
            params = message.get("params")
            if not isinstance(params, dict):
                params = {}
            requested = params.get("protocolVersion")
            version = requested if requested in _PROTOCOL_VERSIONS else _DEFAULT_VERSION
            instructions = (
                "Use these tools to work with the owner's logged footage. "
                "find_footage (paid, about $0.001 per call) searches the logs and returns ranked moments "
                "with an answer_id; pass that answer_id to cut_reel to build a reel. "
                "clip_details (free) reads one clip's log. cut_reel (free, local ffmpeg) cuts an MP4 "
                "from an answer_id or an ordered picks selection. footage_stats (free) reports totals. "
                f"Your session allowance is ${self.allowance_usd:.2f}; paid calls stop when it is spent."
            )
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "dailies", "version": "0.1.0"},
                    "instructions": instructions,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self._tools()}}
        if method == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict):
                params = {}
            name = params.get("name")
            if name not in ("find_footage", "clip_details", "cut_reel", "footage_stats"):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {name}"},
                }
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            result = self._call_tool(name, arguments)
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": "Method not found"},
        }

    def serve(self, stdin, stdout) -> None:
        for line in stdin:
            if line is None:
                continue
            text = line.strip()
            if not text:
                continue
            try:
                message = json.loads(text)
            except ValueError:
                stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n")
                stdout.flush()
                continue
            if not isinstance(message, dict):
                stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n")
                stdout.flush()
                continue
            resp = self.handle(message)
            if resp is not None:
                stdout.write(json.dumps(resp) + "\n")
                stdout.flush()

    # -- tools schema ---------------------------------------------------
    @staticmethod
    def _tools() -> list:
        return [
            {
                "name": "find_footage",
                "description": (
                    "Search the owner's logged footage with a plain-words question and get ranked moments "
                    "from the logs, each with its clip, timestamp and text. Costs about $0.001 (a tenth of a "
                    "cent) per call against the session allowance. Results carry an answer_id: pass it to "
                    "cut_reel to cut a reel of the picks."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": "Plain-words question, e.g. 'people dancing'."},
                        "verify": {"type": "boolean", "description": "Re-check picks against the reels (default true)."},
                        "max_results": {"type": "integer", "minimum": 1, "maximum": 20, "description": "Max results, 1..20 (default 8)."},
                    },
                    "required": ["question"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "clip_details",
                "description": (
                    "Read one clip's full log for free: its summary parts (setting, people, quality, tags) and "
                    "its moments/quotes with timestamps. Pass the clip_id from find_footage."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "clip_id": {"type": "integer", "description": "Clip id from find_footage."},
                    },
                    "required": ["clip_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "cut_reel",
                "description": (
                    "Cut an MP4 reel for free (local ffmpeg) from a find_footage answer_id, or from an ordered "
                    "picks list of answer_id/rank pairs taken across answers. Pass either answer_id or picks, "
                    "never both. Returns the output path."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "answer_id": {"type": "integer", "description": "Answer id from find_footage."},
                        "picks": {
                            "type": "array",
                            "description": "Ordered selection across answers.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "answer_id": {"type": "integer"},
                                    "rank": {"type": "integer"},
                                },
                                "required": ["answer_id", "rank"],
                                "additionalProperties": False,
                            },
                        },
                        "title": {"type": "string", "description": "Title/question for a picks reel."},
                        "size": {"type": "string", "description": "'auto' or WxH, e.g. '1920x1080' (default auto)."},
                        "label": {"type": "boolean", "description": "Burn source filename and time into each shot (default false)."},
                        "max_items": {"type": "integer", "description": "Max shots (default 12)."},
                        "pre": {"type": "number", "description": "Seconds before each moment (default 1.0)."},
                        "post": {"type": "number", "description": "Seconds after each moment (default 4.0)."},
                    },
                    "required": [],
                    "additionalProperties": False,
                },
            },
            {
                "name": "footage_stats",
                "description": "Report free catalog totals: logged clips/reels/hours, moments, quotes, scope and session spending.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                },
            },
        ]

    def _call_tool(self, name: str, arguments) -> dict:
        if not isinstance(arguments, dict):
            return _tool_error("arguments must be an object")
        if name == "find_footage":
            return self._find_footage(arguments)
        if name == "clip_details":
            return self._clip_details(arguments)
        if name == "cut_reel":
            return self._cut_reel(arguments)
        if name == "footage_stats":
            return self._footage_stats(arguments)
        return _tool_error(f"Unknown tool: {name}")

    # -- find_footage ---------------------------------------------------
    def _find_footage(self, arguments: dict) -> dict:
        question = arguments.get("question")
        if not isinstance(question, str) or not question.strip():
            return _tool_error("question is required and must be a non-empty string")
        verify = arguments.get("verify", True)
        if not isinstance(verify, bool):
            return _tool_error("verify must be a boolean")
        max_results = arguments.get("max_results", 8)
        if not _is_int(max_results) or not (1 <= int(max_results) <= 20):
            return _tool_error("max_results must be an integer between 1 and 20")
        max_results = int(max_results)
        try:
            client = self._ensure_client()
        except ValueError as exc:
            msg = str(exc) or "MODEL_API_KEY must be set"
            if "MODEL_API_KEY" not in msg:
                msg = f"{msg} (set MODEL_API_KEY)"
            return _tool_error(msg)
        try:
            result = ask_mod.ask(
                self.work,
                question,
                client=client,
                governor=self.governor,
                top=max_results,
                verify=verify,
                rewatch=False,
            )
        except ValueError as exc:
            msg = str(exc) or "MODEL_API_KEY must be set"
            if "MODEL_API_KEY" not in msg:
                msg = f"{msg} (set MODEL_API_KEY)"
            return _tool_error(msg)
        except Exception as exc:
            return _tool_error(str(exc) or type(exc).__name__)
        try:
            answer_id = int(result.get("answer_id"))
        except (TypeError, ValueError):
            return _tool_error("ask returned no answer_id")
        raw_results = result.get("results") if isinstance(result.get("results"), list) else []
        conn = None
        try:
            conn = db.connect(self.work)
            out_results: list[dict] = []
            lines: list[str] = []
            stopped = bool(result.get("stopped_for_budget"))
            if stopped:
                lines.append(
                    "Budget stopped: these are keyword matches from the logs that were not re-checked."
                )
            for r in raw_results:
                if not isinstance(r, dict):
                    continue
                try:
                    clip_id = int(r.get("clip_id"))
                except (TypeError, ValueError):
                    continue
                row = conn.execute("SELECT width, height, skip_reason FROM clips WHERE id=?", (clip_id,)).fetchone()
                if row is not None:
                    if row["skip_reason"] == "excluded":
                        continue
                    try:
                        width = row["width"]
                        height = row["height"]
                    except Exception:
                        width, height = None, None
                    try:
                        portrait = int(height) > int(width)
                    except (TypeError, ValueError):
                        portrait = False
                else:
                    portrait = False
                try:
                    src_time = float(r.get("src_time") or 0.0)
                except (TypeError, ValueError):
                    src_time = 0.0
                rank = r.get("rank")
                try:
                    rank_int = int(rank)
                except (TypeError, ValueError):
                    rank_int = len(out_results) + 1
                relpath = r.get("relpath") or ""
                kind = r.get("kind") or ""
                text = r.get("text") or ""
                verified = r.get("verified")
                if verified not in (True, False, None):
                    verified = None
                dur = r.get("duration")
                try:
                    dur_f = float(dur) if dur is not None else None
                except (TypeError, ValueError):
                    dur_f = None
                entry = {
                    "rank": rank_int,
                    "clip_id": clip_id,
                    "file": relpath,
                    "at": round(src_time, 1),
                    "clock": _clock(src_time),
                    "kind": kind,
                    "text": text,
                    "verified": verified,
                    "duration": dur_f,
                    "portrait": bool(portrait),
                }
                out_results.append(entry)
                if verified is True:
                    mark = "[seen]"
                elif verified is None:
                    mark = "[index]"
                else:
                    mark = "[unconfirmed]"
                lines.append(f"{rank_int}. {relpath} @ {entry['clock']} {mark} {text}")
            lines.append(f"Pass answer_id={answer_id} to cut_reel to cut these shots.")
            content = {
                "answer_id": answer_id,
                "question": question,
                "cost_usd": float(result.get("cost_usd") or 0.0),
                "stopped_for_budget": stopped,
                "results": out_results,
            }
            return _tool_ok("\n".join(lines), content)
        except Exception as exc:
            return _tool_error(str(exc) or type(exc).__name__)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # -- clip_details ---------------------------------------------------
    def _clip_details(self, arguments: dict) -> dict:
        clip_id = arguments.get("clip_id")
        if not _is_int(clip_id):
            return _tool_error("clip_id is required and must be an integer")
        clip_id = int(clip_id)
        conn = None
        try:
            conn = db.connect(self.work)
            card = search_mod.clip_card(conn, clip_id)
            if card is None:
                return _tool_error(f"clip {clip_id} not found")
            row = conn.execute("SELECT skip_reason FROM clips WHERE id=?", (clip_id,)).fetchone()
            if row is not None and row["skip_reason"] == "excluded":
                return _tool_error(f"clip {clip_id} not found")
            width = card.get("width")
            height = card.get("height")
            try:
                portrait = int(height) > int(width)
            except (TypeError, ValueError):
                portrait = False
            parts_in = card.get("parts") if isinstance(card.get("parts"), list) else []
            parts = []
            for p in parts_in:
                if not isinstance(p, dict):
                    continue
                parts.append({
                    "summary": p.get("summary"),
                    "kind": p.get("kind"),
                    "setting": p.get("setting"),
                    "people": p.get("people"),
                    "quality": p.get("quality"),
                    "tags": p.get("tags"),
                    "src_start": p.get("src_start"),
                    "src_end": p.get("src_end"),
                })
            moments_in = card.get("moments") if isinstance(card.get("moments"), list) else []
            moments_out = []
            decorated = []
            for m in moments_in:
                if not isinstance(m, dict):
                    continue
                try:
                    st = float(m.get("src_time") or 0.0)
                except (TypeError, ValueError):
                    st = 0.0
                decorated.append((st, m))
            decorated.sort(key=lambda x: x[0])
            for st, m in decorated:
                moments_out.append({
                    "kind": m.get("kind"),
                    "at": round(st, 1),
                    "clock": _clock(st),
                    "text": m.get("text"),
                })
            duration = card.get("duration")
            try:
                duration_f = float(duration) if duration is not None else None
            except (TypeError, ValueError):
                duration_f = None
            try:
                width_i = int(width) if width is not None else None
            except (TypeError, ValueError):
                width_i = None
            try:
                height_i = int(height) if height is not None else None
            except (TypeError, ValueError):
                height_i = None
            content = {
                "clip_id": clip_id,
                "file": card.get("relpath") or "",
                "duration": duration_f,
                "width": width_i,
                "height": height_i,
                "portrait": bool(portrait),
                "parts": parts,
                "moments": moments_out,
            }
            lines = [f"Clip {clip_id} {content['file']} {content['duration']}s {content['width']}x{content['height']} portrait={content['portrait']}"]
            for p in parts:
                lines.append(f"Part: {p.get('summary') or ''}")
            for m in moments_out:
                lines.append(f" {m['clock']} {m['kind']}: {m['text']}")
            return _tool_ok("\n".join(lines), content)
        except Exception as exc:
            return _tool_error(str(exc) or type(exc).__name__)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # -- cut_reel -------------------------------------------------------
    def _cut_reel(self, arguments: dict) -> dict:
        has_answer = "answer_id" in arguments and arguments.get("answer_id") is not None
        has_picks = "picks" in arguments and arguments.get("picks") is not None
        if has_answer and has_picks:
            return _tool_error("pass either answer_id or picks, not both")
        if not has_answer and not has_picks:
            return _tool_error("pass either answer_id or picks")
        title = arguments.get("title")
        if title is not None and not isinstance(title, str):
            return _tool_error("title must be a string")
        size = arguments.get("size", "auto")
        if not isinstance(size, str):
            return _tool_error("size must be a string")
        label = arguments.get("label", False)
        if not isinstance(label, bool):
            return _tool_error("label must be a boolean")
        max_items = arguments.get("max_items", 12)
        if not _is_int(max_items):
            return _tool_error("max_items must be an integer")
        max_items = int(max_items)
        pre = arguments.get("pre", 1.0)
        post = arguments.get("post", 4.0)
        if not _is_number(pre) or not _is_number(post):
            return _tool_error("pre and post must be numbers")
        pre = float(pre)
        post = float(post)
        cut_answer_id: int | None = None
        if has_answer:
            aid = arguments.get("answer_id")
            if not _is_int(aid):
                return _tool_error("answer_id must be an integer")
            aid = int(aid)
            conn = None
            try:
                conn = db.connect(self.work)
                row = conn.execute("SELECT id FROM answers WHERE id=?", (aid,)).fetchone()
                if row is None:
                    return _tool_error(f"answer {aid} not found")
                cut_answer_id = aid
            except Exception as exc:
                return _tool_error(str(exc) or type(exc).__name__)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        else:
            picks = arguments.get("picks")
            if not isinstance(picks, list) or not picks:
                return _tool_error("picks must be a non-empty array")
            copied: list[dict] = []
            conn = None
            try:
                conn = db.connect(self.work)
                for pick in picks:
                    if not isinstance(pick, dict):
                        return _tool_error("each pick must be an object with answer_id and rank")
                    pain = pick.get("answer_id")
                    prank = pick.get("rank")
                    if not _is_int(pain) or not _is_int(prank):
                        return _tool_error("each pick must have integer answer_id and rank")
                    row = conn.execute("SELECT result FROM answers WHERE id=?", (int(pain),)).fetchone()
                    if row is None:
                        return _tool_error(f"answer {int(pain)} not found")
                    try:
                        payload = json.loads(row["result"])
                    except (TypeError, ValueError):
                        return _tool_error(f"answer {int(pain)} has no stored results")
                    results = payload.get("results") if isinstance(payload, dict) else None
                    if not isinstance(results, list):
                        return _tool_error(f"answer {int(pain)} has no stored results")
                    found = None
                    for r in results:
                        if not isinstance(r, dict):
                            continue
                        try:
                            if int(r.get("rank")) == int(prank):
                                found = r
                                break
                        except (TypeError, ValueError):
                            continue
                    if found is None:
                        return _tool_error(f"rank {int(prank)} not found in answer {int(pain)}")
                    new_r = dict(found)
                    new_r["rank"] = len(copied) + 1
                    copied.append(new_r)
                question = title if title else "agent selection"
                payload_out = {"question": question, "mode": "agent", "results": copied}
                cur = conn.execute(
                    "INSERT INTO answers (question, mode, result, cost_usd, created_at) VALUES (?,?,?,?,?)",
                    (question, "agent", json.dumps(payload_out), 0.0, db.now()),
                )
                conn.commit()
                cut_answer_id = int(cur.lastrowid)
            except Exception as exc:
                return _tool_error(str(exc) or type(exc).__name__)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        try:
            outcome = cut_mod.cut(
                self.work,
                int(cut_answer_id),
                size=size,
                label=label,
                max_items=max_items,
                pre=pre,
                post=post,
                lut=getattr(self, "lut", None),
            )
        except Exception as exc:
            return _tool_error(str(exc) or type(exc).__name__)
        if not outcome.get("out"):
            return _tool_error(f"nothing could be cut for answer {int(cut_answer_id)}")
        duration = float(outcome.get("duration") or 0.0)
        segments = int(outcome.get("segments") or 0)
        skipped = outcome.get("skipped")
        try:
            skipped_i = int(skipped) if skipped is not None else 0
        except (TypeError, ValueError):
            skipped_i = 0
        out = outcome.get("out")
        content = {
            "answer_id": int(cut_answer_id),
            "out": out,
            "duration": duration,
            "segments": segments,
            "skipped": skipped_i,
            "size": outcome.get("size") or size,
        }
        text = f"Cut {segments} shots, {duration:.1f} s -> {out}"
        return _tool_ok(text, content)

    # -- footage_stats --------------------------------------------------
    def _footage_stats(self, arguments: dict) -> dict:
        conn = None
        try:
            conn = db.connect(self.work)
            stats = search_mod.stats(conn)
            row = conn.execute("SELECT COUNT(*) AS n FROM clips WHERE skip_reason IS NULL").fetchone()
            clips_in_scope = int(row["n"]) if row is not None else 0
            row2 = conn.execute("SELECT COALESCE(SUM(duration), 0) AS s FROM clips WHERE skip_reason IS NULL").fetchone()
            total = float(row2["s"]) if row2 is not None and row2["s"] is not None else 0.0
            hours_in_scope = total / 3600.0
            spent = float(self.governor.spent())
            session_spent = spent - float(self.start_spent)
            content = dict(stats)
            content.update({
                "clips_in_scope": clips_in_scope,
                "hours_in_scope": float(hours_in_scope),
                "spent_usd": float(spent),
                "budget_usd": 10.0,
                "session_spent_usd": float(session_spent),
                "session_allowance_usd": float(self.allowance_usd),
            })
            text = (
                f"Logged: {stats.get('clips_logged')} clips in {stats.get('reels_logged')} reels, "
                f"{stats.get('hours_logged'):.2f} hours, {stats.get('moments')} moments, {stats.get('quotes')} quotes.\n"
                f"In scope: {clips_in_scope} clips, {hours_in_scope:.2f} hours.\n"
                f"Spent ${spent:.4f} of $10.00 budget; this session ${session_spent:.4f} of ${self.allowance_usd:.2f} allowance."
            )
            return _tool_ok(text, content)
        except Exception as exc:
            return _tool_error(str(exc) or type(exc).__name__)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("mcp", help="Serve footage tools over MCP stdio")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--cap", type=float, default=9.0)
    parser.add_argument("--allowance", type=float, default=0.05)
    parser.add_argument("--lut", default=None, help="A .cube LUT that cut_reel applies to log footage")
    parser.set_defaults(func=run)


def run(args) -> int:
    work = getattr(args, "work")
    cap = float(getattr(args, "cap", 9.0))
    allowance = float(getattr(args, "allowance", 0.05))
    server = McpServer(work, cap_usd=cap, allowance_usd=allowance)
    lut = getattr(args, "lut", None)
    if lut and os.path.isfile(lut):
        server.lut = os.path.abspath(lut)
    try:
        print(f"mcp: dailies ready on stdio, allowance ${allowance}", file=sys.stderr)
        server.serve(sys.stdin, sys.stdout)
    finally:
        server.close()
    return 0
