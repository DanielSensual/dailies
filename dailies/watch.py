"""Watch reels with Muse Ember through the budget governor (brief B5)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import sys
import time

from dailies import db, prompts
from dailies.governor import BudgetExceeded, Governor, TierExceeded
from dailies.meta import MetaClient, MetaError

_TC_RE = re.compile(r"\d+:\d+:\d+|\d+:\d+")


def parse_tc(text) -> float | None:
    """First clock time in the string, in seconds, else None."""
    if not isinstance(text, str):
        return None
    m = _TC_RE.search(text)
    if m is None:
        return None
    parts = m.group(0).split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        h, mi, s = nums
        if mi >= 60 or s >= 60:
            return None
        return float(h * 3600 + mi * 60 + s)
    if len(nums) == 2:
        mi, s = nums
        if mi >= 60 or s >= 60:
            return None
        return float(mi * 60 + s)
    return None


def estimate_tokens(duration: float) -> int:
    return int(duration * 90) + 3000


def _str_list(value) -> list:
    return value if isinstance(value, list) else []


def _error_msg(exc: Exception) -> str:
    msg = str(exc)
    if not msg:
        msg = type(exc).__name__
    return msg[:300]


def store_log(conn, reel_id: int, payload: dict) -> dict:
    """Turn one reel's reply into logs/moments/search rows. Replaces existing rows."""
    reel_id = int(reel_id)
    clips_list = payload.get("clips") if isinstance(payload, dict) else None
    if not isinstance(clips_list, list):
        clips_list = []
    items = [dict(r) for r in conn.execute(
        "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (reel_id,)).fetchall()]
    by_seq: dict[int, dict] = {}
    for it in items:
        try:
            by_seq[int(it["seq"])] = it
        except (TypeError, ValueError, KeyError):
            continue
    conn.execute("DELETE FROM logs WHERE reel_id=?", (reel_id,))
    conn.execute("DELETE FROM moments WHERE reel_id=?", (reel_id,))
    conn.execute("DELETE FROM search WHERE reel_id=?", (reel_id,))

    n_clips = 0
    n_moments = 0
    n_quotes = 0
    dropped = 0
    seen: set[int] = set()

    for entry in clips_list:
        if not isinstance(entry, dict):
            dropped += 1
            continue
        n = entry.get("n")
        if n is None or isinstance(n, bool):
            dropped += 1
            continue
        try:
            seq = int(n) - 1
        except (TypeError, ValueError):
            dropped += 1
            continue
        item = by_seq.get(seq)
        if item is None or seq in seen:
            dropped += 1
            continue
        seen.add(seq)
        clip_id = int(item["clip_id"])
        quality = _str_list(entry.get("quality"))
        sounds = _str_list(entry.get("sounds"))
        screen_text = _str_list(entry.get("text"))
        tags = _str_list(entry.get("tags"))
        conn.execute(
            "INSERT INTO logs (reel_id, seq, clip_id, kind, summary, setting, people, speech, language,"
            " quality, sounds, screen_text, tags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (reel_id, seq, clip_id, entry.get("kind"), entry.get("summary"), entry.get("setting"),
             entry.get("people"), entry.get("speech"), entry.get("language"),
             json.dumps(quality), json.dumps(sounds), json.dumps(screen_text), json.dumps(tags)),
        )
        n_clips += 1
        # Search row for the clip: summary/setting/people + tags/sounds/screen text.
        body_parts: list[str] = []
        for val in (entry.get("summary"), entry.get("setting"), entry.get("people")):
            if isinstance(val, str) and val:
                body_parts.append(val)
        for lst in (tags, sounds, screen_text):
            for s in lst:
                if isinstance(s, str) and s:
                    body_parts.append(s)
        body = " ".join(body_parts)
        src_start = float(item["src_start"])
        conn.execute(
            "INSERT INTO search (body, kind, clip_id, reel_id, seq, src_time) VALUES (?,?,?,?,?,?)",
            (body, "clip", clip_id, reel_id, seq, src_start),
        )
        reel_start = float(item["reel_start"])
        reel_end = float(item["reel_end"])
        for field, kind_label in (("moments", "moment"), ("quotes", "quote")):
            lst = entry.get(field)
            if not isinstance(lst, list):
                continue
            for m in lst:
                if not isinstance(m, dict):
                    dropped += 1
                    continue
                t = parse_tc(m.get("tc"))
                text = m.get("text")
                if t is None or not isinstance(text, str) or not text:
                    dropped += 1
                    continue
                if t < reel_start - 1.0 or t > reel_end + 1.0:
                    dropped += 1
                    continue
                t_clamped = min(max(t, reel_start), reel_end)
                src_time = src_start + (t_clamped - reel_start)
                conn.execute(
                    "INSERT INTO moments (reel_id, seq, clip_id, kind, reel_time, src_time, text)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (reel_id, seq, clip_id, kind_label, t_clamped, src_time, text),
                )
                conn.execute(
                    "INSERT INTO search (body, kind, clip_id, reel_id, seq, src_time) VALUES (?,?,?,?,?,?)",
                    (text, kind_label, clip_id, reel_id, seq, src_time),
                )
                if kind_label == "moment":
                    n_moments += 1
                else:
                    n_quotes += 1
    conn.commit()
    return {"clips": n_clips, "moments": n_moments, "quotes": n_quotes, "dropped": dropped}


def _has_speech(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    clips = payload.get("clips")
    if not isinstance(clips, list):
        return False
    for entry in clips:
        if not isinstance(entry, dict):
            continue
        if entry.get("speech") in ("some", "lots"):
            return True
    return False


def _watch_one(job: dict, client, governor, max_output_tokens: int, speech=None) -> dict:
    """Worker: upload + reserve + respond + settle for one reel. No SQLite here."""
    reel_id = int(job["reel_id"])
    path = job["path"]
    file_id = job.get("file_id")
    new_upload = False
    if speech is None:
        speech = bool(job.get("speech", True))
    else:
        speech = bool(speech)
    if not file_id:
        try:
            file_id = client.upload(path)
            new_upload = True
        except Exception as exc:
            return {"reel_id": reel_id, "budget": False, "new_upload": False,
                    "file_id": None, "ledger_id": None, "status": "error",
                    "reply": None, "error": _error_msg(exc),
                    "speech_budget": False, "speech_attempted": False,
                    "speech_ledger_id": None, "speech_reply": None, "speech_error": None}
    try:
        reservation = governor.reserve(
            "watch", f"reel:{reel_id}", estimate_tokens(float(job["duration"])), max_output_tokens)
    except (BudgetExceeded, TierExceeded):
        return {"reel_id": reel_id, "budget": True, "new_upload": new_upload,
                "file_id": file_id, "ledger_id": None, "status": "budget",
                "reply": None, "error": None,
                "speech_budget": False, "speech_attempted": False,
                "speech_ledger_id": None, "speech_reply": None, "speech_error": None}
    items = job["items"]
    try:
        reply = client.respond(
            [{"type": "input_file", "file_id": file_id},
             {"type": "input_text", "text": prompts.watch_prompt(items)}],
            max_output_tokens=max_output_tokens, effort=prompts.EFFORT, schema=prompts.SCHEMA,
            schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
    except MetaError as exc:
        err = _error_msg(exc)
        if exc.retryable:
            governor.settle(reservation, None, status="unknown", error=err)
        else:
            governor.settle(reservation, None, status="failed", error=err)
        return {"reel_id": reel_id, "budget": False, "new_upload": new_upload,
                "file_id": file_id, "ledger_id": int(reservation), "status": "error",
                "reply": None, "error": err,
                "speech_budget": False, "speech_attempted": False,
                "speech_ledger_id": None, "speech_reply": None, "speech_error": None}
    except Exception as exc:
        err = _error_msg(exc)
        governor.settle(reservation, None, status="unknown", error=err)
        return {"reel_id": reel_id, "budget": False, "new_upload": new_upload,
                "file_id": file_id, "ledger_id": int(reservation), "status": "error",
                "reply": None, "error": err,
                "speech_budget": False, "speech_attempted": False,
                "speech_ledger_id": None, "speech_reply": None, "speech_error": None}
    usage = reply.get("usage") if isinstance(reply, dict) else None
    response_id = reply.get("id") if isinstance(reply, dict) else None
    latency = reply.get("latency") if isinstance(reply, dict) else None
    governor.settle(reservation, usage, status="ok", response_id=response_id, latency=latency)
    payload = reply.get("json") if isinstance(reply, dict) else None
    if isinstance(payload, dict) and isinstance(payload.get("clips"), list):
        status = "ok"
    else:
        status = "invalid"
    speech_budget = False
    speech_attempted = False
    speech_ledger_id = None
    speech_reply = None
    speech_error = None
    if speech and status == "ok" and _has_speech(payload):
        try:
            speech_reservation = governor.reserve(
                "watch", f"reel:{reel_id}:speech",
                estimate_tokens(float(job["duration"])) + 600, 4000)
        except (BudgetExceeded, TierExceeded):
            speech_budget = True
            return {"reel_id": reel_id, "budget": False, "new_upload": new_upload,
                    "file_id": file_id, "ledger_id": int(reservation), "status": status,
                    "reply": reply, "error": None, "speech_budget": True,
                    "speech_attempted": False, "speech_ledger_id": None,
                    "speech_reply": None, "speech_error": None}
        speech_attempted = True
        speech_ledger_id = int(speech_reservation)
        try:
            speech_reply = client.respond_messages(
                prompts.followup_messages(file_id, items, prompts.speech_followup()),
                max_output_tokens=4000, effort=prompts.EFFORT, schema=prompts.SCHEMA,
                schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
        except MetaError as exc:
            err = _error_msg(exc)
            if exc.retryable:
                governor.settle(speech_reservation, None, status="unknown", error=err)
            else:
                governor.settle(speech_reservation, None, status="failed", error=err)
            speech_reply = None
            speech_error = err
        except Exception as exc:
            err = _error_msg(exc)
            governor.settle(speech_reservation, None, status="unknown", error=err)
            speech_reply = None
            speech_error = err
        else:
            s_usage = speech_reply.get("usage") if isinstance(speech_reply, dict) else None
            s_response_id = speech_reply.get("id") if isinstance(speech_reply, dict) else None
            s_latency = speech_reply.get("latency") if isinstance(speech_reply, dict) else None
            governor.settle(speech_reservation, s_usage, status="ok",
                            response_id=s_response_id, latency=s_latency)
            speech_error = None
    return {"reel_id": reel_id, "budget": False, "new_upload": new_upload,
            "file_id": file_id, "ledger_id": int(reservation), "status": status,
            "reply": reply, "error": None, "speech_budget": speech_budget,
            "speech_attempted": speech_attempted, "speech_ledger_id": speech_ledger_id,
            "speech_reply": speech_reply, "speech_error": speech_error}


def watch(work: str, *, client=None, governor=None, cap_usd: float = 9.0, jobs: int = 8,
          limit: int | None = None, max_output_tokens: int = 8000, force: bool = False,
          retry_invalid: bool = False, speech: bool = True) -> dict:
    created_governor = False
    if client is None:
        client = MetaClient()
    if governor is None:
        governor = Governor(work, cap_usd)
        created_governor = True
    start = time.monotonic()
    conn = db.connect(work)
    try:
        spent_before = float(governor.spent())
        reels_rows = [dict(r) for r in conn.execute("SELECT * FROM reels ORDER BY id").fetchall()]
        candidates: list[dict] = []
        for reel in reels_rows:
            if reel.get("path") is None or reel.get("error") is not None:
                continue
            if force:
                candidates.append(reel)
                continue
            wrow = conn.execute("SELECT * FROM watches WHERE reel_id=?", (int(reel["id"]),)).fetchone()
            if wrow is None:
                candidates.append(reel)
            elif wrow["status"] == "error":
                candidates.append(reel)
            elif wrow["status"] == "invalid" and retry_invalid:
                candidates.append(reel)
        skipped = len(reels_rows) - len(candidates)
        taken = candidates
        if limit is not None:
            taken = candidates[:limit] if limit > 0 else []
        jobs_list: list[dict] = []
        for reel in taken:
            rid = int(reel["id"])
            items = [dict(r) for r in conn.execute(
                "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (rid,)).fetchall()]
            urow = conn.execute("SELECT * FROM uploads WHERE reel_id=?", (rid,)).fetchone()
            file_id = urow["file_id"] if urow is not None else None
            if not file_id:
                file_id = None
            duration = reel.get("duration")
            jobs_list.append({
                "reel_id": rid,
                "path": reel["path"],
                "duration": float(duration) if duration is not None else 0.0,
                "file_id": file_id,
                "items": items,
                "speech": bool(speech),
            })

        watched = 0
        invalid = 0
        failed = 0
        speech_passes = 0
        lines = 0
        stopped_for_budget = False
        done = 0
        footage_seconds = 0.0

        if jobs_list:
            n_jobs = max(1, int(jobs)) if jobs else 1
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_jobs) as ex:
                pending: dict = {}
                idx = 0

                def submit_next():
                    nonlocal idx
                    while idx < len(jobs_list) and len(pending) < n_jobs and not stopped_for_budget:
                        job = jobs_list[idx]
                        idx += 1
                        pending[ex.submit(_watch_one, job, client, governor, max_output_tokens)] = job

                submit_next()
                while pending:
                    done_futs, _ = concurrent.futures.wait(
                        list(pending.keys()), return_when=concurrent.futures.FIRST_COMPLETED)
                    for fut in done_futs:
                        job = pending.pop(fut)
                        try:
                            result = fut.result()
                        except Exception as exc:
                            result = {"reel_id": int(job["reel_id"]), "budget": False,
                                      "new_upload": False, "file_id": None, "ledger_id": None,
                                      "status": "error", "reply": None,
                                      "error": _error_msg(exc)}
                        if result.get("budget"):
                            stopped_for_budget = True
                            continue
                        rid = int(job["reel_id"])
                        if result.get("new_upload") and result.get("file_id"):
                            try:
                                nbytes = os.path.getsize(str(job["path"]))
                            except OSError:
                                nbytes = None
                            conn.execute(
                                "INSERT OR REPLACE INTO uploads (reel_id, file_id, bytes, uploaded_at)"
                                " VALUES (?,?,?,?)",
                                (rid, result["file_id"], nbytes, db.now()))
                        status = result.get("status")
                        ledger_id = result.get("ledger_id")
                        reply = result.get("reply")
                        raw = None
                        err = None
                        if status == "ok":
                            payload = reply.get("json") if isinstance(reply, dict) else None
                            raw = json.dumps(payload)
                            watched += 1
                            footage_seconds += float(job["duration"])
                        elif status == "invalid":
                            text = reply.get("text") if isinstance(reply, dict) else None
                            raw = text if isinstance(text, str) else ("" if text is None else str(text))
                            invalid += 1
                        else:
                            status = "error"
                            err = result.get("error") or "unknown error"
                            failed += 1
                        conn.execute(
                            "INSERT OR REPLACE INTO watches (reel_id, status, ledger_id, prompt_version, raw, error, watched_at)"
                            " VALUES (?,?,?,?,?,?,?)",
                            (rid, status, ledger_id, prompts.PROMPT_VERSION, raw, err, db.now()))
                        if status == "ok":
                            payload = reply.get("json") if isinstance(reply, dict) else None
                            if isinstance(payload, dict):
                                store_log(conn, rid, payload)
                        if result.get("speech_budget"):
                            stopped_for_budget = True
                        if result.get("speech_attempted"):
                            s_ledger_id = result.get("speech_ledger_id")
                            s_reply = result.get("speech_reply")
                            s_error = result.get("speech_error")
                            if s_error is not None:
                                p_status = "error"
                                p_found = 0
                                p_stored = 0
                                p_raw = None
                                p_error = s_error
                            else:
                                s_payload = s_reply.get("json") if isinstance(s_reply, dict) else None
                                if isinstance(s_payload, dict) and isinstance(s_payload.get("hits"), list):
                                    p_status = "ok"
                                    p_found = len(s_payload["hits"])
                                    p_raw = json.dumps(s_payload)
                                    p_error = None
                                    by_seq: dict[int, dict] = {}
                                    for it in job["items"]:
                                        try:
                                            by_seq[int(it["seq"])] = it
                                        except (TypeError, ValueError, KeyError):
                                            continue
                                    surviving = []
                                    for hit in s_payload["hits"]:
                                        if not isinstance(hit, dict):
                                            continue
                                        n = hit.get("n")
                                        if n is None or isinstance(n, bool):
                                            continue
                                        try:
                                            seq = int(n) - 1
                                        except (TypeError, ValueError):
                                            continue
                                        item = by_seq.get(seq)
                                        if item is None:
                                            continue
                                        t = parse_tc(hit.get("tc"))
                                        if t is None:
                                            continue
                                        text = hit.get("text")
                                        if not isinstance(text, str) or not text:
                                            continue
                                        try:
                                            reel_start = float(item["reel_start"])
                                            reel_end = float(item["reel_end"])
                                            src_start = float(item["src_start"])
                                            clip_id = int(item["clip_id"])
                                        except (TypeError, ValueError, KeyError):
                                            continue
                                        if t < reel_start - 1.0 or t > reel_end + 1.0:
                                            continue
                                        t_clamped = min(max(t, reel_start), reel_end)
                                        src_time = src_start + (t_clamped - reel_start)
                                        surviving.append({
                                            "seq": seq,
                                            "clip_id": clip_id,
                                            "reel_time": t_clamped,
                                            "src_time": src_time,
                                            "text": text,
                                        })
                                    p_stored = len(surviving)
                                    if surviving:
                                        conn.execute(
                                            "DELETE FROM moments WHERE reel_id=? AND kind='quote'",
                                            (rid,))
                                        conn.execute(
                                            "DELETE FROM search WHERE reel_id=? AND kind='quote'",
                                            (rid,))
                                        for s in surviving:
                                            conn.execute(
                                                "INSERT INTO moments (reel_id, seq, clip_id, kind, reel_time, src_time, text)"
                                                " VALUES (?,?,?,?,?,?,?)",
                                                (rid, s["seq"], s["clip_id"], "quote",
                                                 s["reel_time"], s["src_time"], s["text"]))
                                            conn.execute(
                                                "INSERT INTO search (body, kind, clip_id, reel_id, seq, src_time)"
                                                " VALUES (?,?,?,?,?,?)",
                                                (s["text"], "quote", s["clip_id"], rid, s["seq"], s["src_time"]))
                                else:
                                    p_status = "invalid"
                                    p_found = 0
                                    p_stored = 0
                                    txt = s_reply.get("text") if isinstance(s_reply, dict) else None
                                    p_raw = txt if isinstance(txt, str) else ("" if txt is None else str(txt))
                                    p_error = None
                            conn.execute(
                                "INSERT OR REPLACE INTO passes (reel_id, name, status, ledger_id, found, stored, raw, error, at)"
                                " VALUES (?,?,?,?,?,?,?,?,?)",
                                (rid, "speech", p_status, s_ledger_id, p_found, p_stored, p_raw, p_error, db.now()))
                            if p_status == "ok":
                                speech_passes += 1
                                lines += p_stored
                        conn.commit()
                        done += 1
                        if done % 20 == 0:
                            spent_run = float(governor.spent()) - spent_before
                            remaining = float(governor.remaining())
                            print(
                                f"watch: {done} reels done, ${spent_run:.4f} this run, ${remaining:.4f} remaining",
                                file=sys.stderr)
                    submit_next()

        cost_usd = float(governor.spent()) - spent_before
        return {
            "watched": int(watched),
            "invalid": int(invalid),
            "failed": int(failed),
            "speech_passes": int(speech_passes),
            "lines": int(lines),
            "skipped": int(skipped),
            "stopped_for_budget": bool(stopped_for_budget),
            "cost_usd": float(cost_usd),
            "footage_hours": float(footage_seconds) / 3600.0,
            "seconds": float(time.monotonic() - start),
        }
    finally:
        try:
            conn.close()
        except Exception:
            pass
        if created_governor:
            governor.close()


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("watch", help="Watch reels with Muse Ember")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--cap", type=float, default=9.0)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--max-output-tokens", type=int, default=8000, dest="max_output_tokens")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--retry-invalid", action="store_true", dest="retry_invalid")
    parser.add_argument("--no-speech", action="store_true", dest="no_speech")
    parser.set_defaults(func=run)


def run(args) -> int:
    try:
        client = MetaClient()
    except ValueError as exc:
        msg = str(exc) or "MODEL_API_KEY must be set"
        if "MODEL_API_KEY" not in msg:
            msg = f"{msg} (set MODEL_API_KEY)"
        print(f"watch: {msg}", file=sys.stderr)
        return 1
    work = getattr(args, "work")
    cap = getattr(args, "cap", 9.0)
    cap = float(cap) if cap is not None else 9.0
    governor = Governor(work, cap)
    try:
        result = watch(
            work,
            client=client,
            governor=governor,
            cap_usd=cap,
            jobs=getattr(args, "jobs", 8) if getattr(args, "jobs", None) is not None else 8,
            limit=getattr(args, "limit", None),
            max_output_tokens=getattr(args, "max_output_tokens", 8000)
            if getattr(args, "max_output_tokens", None) is not None else 8000,
            force=bool(getattr(args, "force", False)),
            retry_invalid=bool(getattr(args, "retry_invalid", False)),
            speech=not bool(getattr(args, "no_speech", False)),
        )
        spent_total = float(governor.spent())
    finally:
        governor.close()
    print(
        f"watch: {result['watched']} watched, {result['invalid']} invalid, {result['failed']} failed, "
        f"{result['skipped']} already done | {result.get('lines', 0)} spoken lines | {result['footage_hours']:.2f} h of footage | "
        f"${result['cost_usd']:.4f} this run | ${spent_total:.4f} of ${cap:.2f} spent"
    )
    return 0
