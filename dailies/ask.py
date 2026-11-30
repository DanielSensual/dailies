"""Ask questions over logged footage (brief B7)."""

from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import time

from dailies import db, prompts, search, watch
from dailies import governor as governor_mod
from dailies.governor import BudgetExceeded, Governor, TierExceeded
from dailies.meta import MetaClient, MetaError


def _error_msg(exc: Exception) -> str:
    msg = str(exc)
    if not msg:
        msg = type(exc).__name__
    return msg[:300]


def _accumulate(totals: dict, reply) -> None:
    if reply is None:
        return
    totals["calls"] += 1
    usage = reply.get("usage") if isinstance(reply, dict) else None
    if not isinstance(usage, dict):
        return
    try:
        totals["input_tokens"] += int(usage.get("input_tokens") or 0)
    except (TypeError, ValueError):
        pass
    inp_details = usage.get("input_tokens_details")
    if isinstance(inp_details, dict):
        try:
            totals["cached_tokens"] += int(inp_details.get("cached_tokens") or 0)
        except (TypeError, ValueError):
            pass
    try:
        totals["output_tokens"] += int(usage.get("output_tokens") or 0)
    except (TypeError, ValueError):
        pass


def _hits_cleaned(reply, items: list[dict]) -> list[dict]:
    payload = reply.get("json") if isinstance(reply, dict) else None
    hits_list = payload.get("hits") if isinstance(payload, dict) else None
    if not isinstance(hits_list, list):
        return []
    by_seq: dict[int, dict] = {}
    for it in items:
        try:
            by_seq[int(it["seq"])] = it
        except (TypeError, ValueError, KeyError):
            continue
    out: list[dict] = []
    for hit in hits_list:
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
        t = watch.parse_tc(hit.get("tc"))
        if t is None:
            continue
        text = hit.get("text")
        if not isinstance(text, str) or not text:
            continue
        try:
            reel_start = float(item["reel_start"])
            reel_end = float(item["reel_end"])
            src_start = float(item["src_start"])
        except (TypeError, ValueError, KeyError):
            continue
        if t < reel_start - 1.0 or t > reel_end + 1.0:
            continue
        t_clamped = min(max(t, reel_start), reel_end)
        src_time = src_start + (t_clamped - reel_start)
        try:
            clip_id = int(item["clip_id"])
        except (TypeError, ValueError, KeyError):
            continue
        out.append({
            "seq": int(seq),
            "clip_id": clip_id,
            "reel_time": float(t_clamped),
            "src_time": float(src_time),
            "text": text,
        })
    return out


def _reel_worker(job: dict, client, governor) -> dict:
    reel_id = int(job["reel_id"])
    ref = str(job["ref"])
    try:
        reservation = governor.reserve(
            "ask", ref, watch.estimate_tokens(float(job["duration"])) + 600, 1500)
    except (BudgetExceeded, TierExceeded):
        return {"reel_id": reel_id, "budget": True, "reply": None}
    items = job["items"]
    try:
        reply = client.respond_messages(
            prompts.followup_messages(job["file_id"], items, prompts.ask_followup(job["question"])),
            max_output_tokens=1500, effort=prompts.EFFORT, schema=prompts.SCHEMA,
            schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel_id)
    except MetaError as exc:
        err = _error_msg(exc)
        if exc.retryable:
            governor.settle(reservation, None, status="unknown", error=err)
        else:
            governor.settle(reservation, None, status="failed", error=err)
        return {"reel_id": reel_id, "budget": False, "reply": None, "error": err}
    except Exception as exc:
        err = _error_msg(exc)
        governor.settle(reservation, None, status="unknown", error=err)
        return {"reel_id": reel_id, "budget": False, "reply": None, "error": err}
    usage = reply.get("usage") if isinstance(reply, dict) else None
    response_id = reply.get("id") if isinstance(reply, dict) else None
    latency = reply.get("latency") if isinstance(reply, dict) else None
    governor.settle(reservation, usage, status="ok", response_id=response_id, latency=latency)
    return {"reel_id": reel_id, "budget": False, "reply": reply}


def _run_reel_jobs(jobs_list: list[dict], client, governor, jobs: int):
    replies: dict[int, object] = {}
    stopped = False
    if not jobs_list:
        return replies, stopped
    n_jobs = max(1, int(jobs)) if jobs else 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=n_jobs) as ex:
        pending: dict = {}
        idx = 0

        def submit_next():
            nonlocal idx
            while idx < len(jobs_list) and len(pending) < n_jobs and not stopped:
                job = jobs_list[idx]
                idx += 1
                pending[ex.submit(_reel_worker, job, client, governor)] = job

        submit_next()
        while pending:
            done_futs, _ = concurrent.futures.wait(
                list(pending.keys()), return_when=concurrent.futures.FIRST_COMPLETED)
            for fut in done_futs:
                job = pending.pop(fut)
                try:
                    result = fut.result()
                except Exception:
                    continue
                if result.get("budget"):
                    stopped = True
                    continue
                reply = result.get("reply")
                if reply is not None:
                    replies[int(job["reel_id"])] = reply
            submit_next()
    return replies, stopped


def _parse_judge(reply, candidates: list, top: int):
    """Return list of (candidate, why) in pick order."""
    picks = None
    if isinstance(reply, dict):
        j = reply.get("json") if isinstance(reply, dict) else None
        if isinstance(j, dict) and isinstance(j.get("picks"), list):
            picks = j["picks"]
    if picks is None:
        sel = candidates[:top] if top >= 0 else candidates
        return [(c, "") for c in sel]
    kept: list = []
    seen: set[int] = set()
    for p in picks:
        if not isinstance(p, dict):
            continue
        pid = p.get("id")
        if isinstance(pid, bool) or not isinstance(pid, int):
            continue
        if pid < 1 or pid > len(candidates):
            continue
        if pid in seen:
            continue
        seen.add(pid)
        why = p.get("why")
        if not isinstance(why, str):
            why = ""
        kept.append((candidates[pid - 1], why))
    return kept[:top] if top >= 0 else kept


def ask(work: str, question: str, *, client=None, governor=None, cap_usd: float = 9.0, top: int = 12,
        verify: bool = True, verify_reels: int = 8, rewatch: bool = False,
        rewatch_kinds: list[str] | None = None, max_cost: float = 0.25, yes: bool = False,
        jobs: int = 8) -> dict:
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
        totals = {"calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0}
        stopped = {"flag": False}
        mode = "rewatch" if rewatch else "index"

        def do_text(ref: str, prompt_text: str, schema: dict, schema_name: str, max_out: int, cache_key: str):
            est = len(prompt_text) // 3 + 400
            try:
                reservation = governor.reserve("ask", ref, est, max_out)
            except (BudgetExceeded, TierExceeded):
                stopped["flag"] = True
                return None
            try:
                reply = client.respond(
                    [{"type": "input_text", "text": prompt_text}],
                    max_output_tokens=max_out, effort=prompts.EFFORT, schema=schema,
                    schema_name=schema_name, cache_key=cache_key)
            except MetaError as exc:
                err = _error_msg(exc)
                if exc.retryable:
                    governor.settle(reservation, None, status="unknown", error=err)
                else:
                    governor.settle(reservation, None, status="failed", error=err)
                return None
            except Exception as exc:
                err = _error_msg(exc)
                governor.settle(reservation, None, status="unknown", error=err)
                return None
            usage = reply.get("usage") if isinstance(reply, dict) else None
            response_id = reply.get("id") if isinstance(reply, dict) else None
            latency = reply.get("latency") if isinstance(reply, dict) else None
            governor.settle(reservation, usage, status="ok", response_id=response_id, latency=latency)
            _accumulate(totals, reply)
            return reply

        plan = None
        candidates_count = 0
        results: list[dict] = []
        estimate = None
        needs_confirmation = False

        if not rewatch:
            # 1. Plan
            prompt_text = prompts.plan_prompt(question)
            reply = do_text("plan", prompt_text, prompts.PLAN_SCHEMA, prompts.PLAN_NAME, 800, "dailies-plan")
            j = reply.get("json") if isinstance(reply, dict) else None
            if isinstance(j, dict) and isinstance(j.get("groups"), list):
                kinds_raw = j.get("kinds")
                want_raw = j.get("want")
                plan = {
                    "groups": j["groups"],
                    "kinds": kinds_raw if isinstance(kinds_raw, list) else [],
                    "want": want_raw if want_raw in ("any", "moments", "quotes", "clips") else "any",
                }
            else:
                words = re.findall(r"\w+", question.lower())
                groups = [[w] for w in words if len(w) > 3][:8]
                plan = {"groups": groups, "kinds": [], "want": "any"}
            # 2. Search
            groups = plan["groups"]
            kinds_plan = plan["kinds"] or None
            want_plan = plan["want"]
            candidates = search.search(conn, groups, kinds=kinds_plan, want=want_plan, limit=60)
            if not candidates and plan["kinds"]:
                candidates = search.search(conn, groups, kinds=None, want=want_plan, limit=60)
            if not candidates and want_plan != "any":
                candidates = search.search(conn, groups, kinds=None, want="any", limit=60)
            candidates_count = len(candidates)
            index_results: list[dict] = []
            if candidates:
                # 3. Judge
                judge_text = prompts.judge_prompt(question, candidates, top)
                jreply = do_text("judge", judge_text, prompts.JUDGE_SCHEMA, prompts.JUDGE_NAME, 1200, "dailies-judge")
                kept = _parse_judge(jreply, candidates, top)
                for cand, why in kept:
                    index_results.append({
                        "rank": 0,
                        "source": "index",
                        "verified": None,
                        "kind": cand["kind"],
                        "text": cand["text"],
                        "why": why,
                        "clip_id": int(cand["clip_id"]),
                        "path": cand["path"],
                        "relpath": cand["relpath"],
                        "duration": cand["duration"],
                        "src_time": float(cand["src_time"]),
                        "reel_id": int(cand["reel_id"]),
                        "seq": int(cand["seq"]),
                        "reel_time": float(cand["reel_time"]),
                    })
                # 4. Verify
                if verify and index_results:
                    seen_reels: list[int] = []
                    seen_set: set[int] = set()
                    for r in index_results:
                        rid = int(r["reel_id"])
                        if rid not in seen_set:
                            seen_set.add(rid)
                            seen_reels.append(rid)
                    verify_reels_list = seen_reels[:verify_reels] if verify_reels is not None else seen_reels
                    jobs_list: list[dict] = []
                    for rid in verify_reels_list:
                        urow = conn.execute("SELECT * FROM uploads WHERE reel_id=?", (rid,)).fetchone()
                        if urow is None:
                            continue
                        file_id = urow["file_id"]
                        items = [dict(r) for r in conn.execute(
                            "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (rid,)).fetchall()]
                        rrow = conn.execute("SELECT duration FROM reels WHERE id=?", (rid,)).fetchone()
                        duration = float(rrow["duration"]) if rrow is not None and rrow["duration"] is not None else 0.0
                        jobs_list.append({
                            "reel_id": rid, "file_id": file_id, "duration": duration,
                            "items": items, "question": question, "ref": f"verify:reel:{rid}",
                        })
                    if jobs_list:
                        replies, budget_stop = _run_reel_jobs(jobs_list, client, governor, jobs)
                        if budget_stop:
                            stopped["flag"] = True
                        for job in jobs_list:
                            rid = int(job["reel_id"])
                            reply = replies.get(rid)
                            if reply is None:
                                continue
                            _accumulate(totals, reply)
                            hits = _hits_cleaned(reply, job["items"])
                            # Update index results on this reel
                            for r in index_results:
                                if int(r["reel_id"]) != rid:
                                    continue
                                matched = False
                                for h in hits:
                                    if int(h["seq"]) != int(r["seq"]):
                                        continue
                                    if r["kind"] == "clip":
                                        matched = True
                                        break
                                    if abs(float(h["reel_time"]) - float(r["reel_time"])) <= 8.0:
                                        matched = True
                                        break
                                r["verified"] = True if matched else False
                            # New rewatch results from hits
                            for h in hits:
                                is_near = False
                                for r in index_results:
                                    if int(r["reel_id"]) != rid:
                                        continue
                                    if int(r["seq"]) != int(h["seq"]):
                                        continue
                                    if abs(float(r["reel_time"]) - float(h["reel_time"])) <= 8.0:
                                        is_near = True
                                        break
                                if is_near:
                                    continue
                                clip_row = conn.execute(
                                    "SELECT path, relpath, duration, skip_reason FROM clips WHERE id=?",
                                    (int(h["clip_id"]),)).fetchone()
                                if clip_row is not None and (clip_row["skip_reason"] if hasattr(clip_row, "keys") else clip_row[3]) is not None:
                                    continue  # outside the owner's scope: never shown
                                if clip_row is None:
                                    path_val = None
                                    relpath_val = ""
                                    duration_val = None
                                else:
                                    try:
                                        path_val = clip_row["path"]
                                    except Exception:
                                        path_val = clip_row[0]
                                    try:
                                        relpath_val = clip_row["relpath"]
                                    except Exception:
                                        relpath_val = clip_row[1]
                                    try:
                                        duration_val = clip_row["duration"]
                                    except Exception:
                                        duration_val = clip_row[2]
                                results.append({
                                    "rank": 0,
                                    "source": "rewatch",
                                    "verified": True,
                                    "kind": "moment",
                                    "text": h["text"],
                                    "why": "",
                                    "clip_id": int(h["clip_id"]),
                                    "path": path_val,
                                    "relpath": relpath_val,
                                    "duration": duration_val,
                                    "src_time": float(h["src_time"]),
                                    "reel_id": rid,
                                    "seq": int(h["seq"]),
                                    "reel_time": float(h["reel_time"]),
                                })
                # 5. Order and rank
                index_true = [r for r in index_results if r["verified"] is True]
                rewatch_new = [r for r in results if r["source"] == "rewatch"]
                rewatch_new_sorted = sorted(rewatch_new, key=lambda r: (int(r["reel_id"]), float(r["reel_time"])))
                index_none = [r for r in index_results if r["verified"] is None]
                index_false = [r for r in index_results if r["verified"] is False]
                ordered = index_true + rewatch_new_sorted + index_none + index_false
                for i, r in enumerate(ordered, start=1):
                    r["rank"] = i
                results = ordered
            else:
                results = []
        else:
            # Rewatch mode
            plan = None
            candidates_count = 0
            # 1. Reels selection
            if rewatch_kinds:
                placeholders = ",".join("?" for _ in rewatch_kinds)
                reels_rows = conn.execute(
                    "SELECT reels.* FROM reels "
                    "JOIN watches ON watches.reel_id = reels.id "
                    "JOIN uploads ON uploads.reel_id = reels.id "
                    "WHERE watches.status='ok' "
                    "AND EXISTS (SELECT 1 FROM reel_items ri JOIN clips c ON c.id = ri.clip_id "
                    "WHERE ri.reel_id = reels.id AND c.skip_reason IS NULL) "
                    f"AND EXISTS (SELECT 1 FROM logs WHERE logs.reel_id = reels.id AND logs.kind IN ({placeholders})) "
                    "ORDER BY reels.id",
                    list(rewatch_kinds)).fetchall()
            else:
                reels_rows = conn.execute(
                    "SELECT reels.* FROM reels "
                    "JOIN watches ON watches.reel_id = reels.id "
                    "JOIN uploads ON uploads.reel_id = reels.id "
                    "WHERE watches.status='ok' "
                    "AND EXISTS (SELECT 1 FROM reel_items ri JOIN clips c ON c.id = ri.clip_id "
                    "WHERE ri.reel_id = reels.id AND c.skip_reason IS NULL) "
                    "ORDER BY reels.id").fetchall()
            reels_list = [dict(r) for r in reels_rows]
            # 2. Price it
            worst_usd = 0.0
            cached_usd = 0.0
            for reel in reels_list:
                t = watch.estimate_tokens(float(reel["duration"]) if reel.get("duration") is not None else 0.0) + 600
                worst_usd += governor_mod.cost(t, 0, 1500)
                cached_usd += governor_mod.cost(t, t, 300)
            estimate = {"reels": len(reels_list), "worst_usd": float(worst_usd), "cached_usd": float(cached_usd)}
            if not yes and worst_usd > max_cost:
                needs_confirmation = True
                cost_usd = float(governor.spent()) - spent_before
                result = {
                    "answer_id": None,
                    "question": question,
                    "mode": mode,
                    "plan": None,
                    "candidates": 0,
                    "results": [],
                    "calls": 0,
                    "input_tokens": 0,
                    "cached_tokens": 0,
                    "output_tokens": 0,
                    "cost_usd": float(cost_usd),
                    "seconds": float(time.monotonic() - start),
                    "stopped_for_budget": bool(stopped["flag"]),
                    "needs_confirmation": True,
                    "estimate": estimate,
                }
                return result
            # 3. Reel calls
            jobs_list = []
            for reel in reels_list:
                rid = int(reel["id"])
                urow = conn.execute("SELECT file_id FROM uploads WHERE reel_id=?", (rid,)).fetchone()
                file_id = urow["file_id"] if urow is not None else None
                items = [dict(r) for r in conn.execute(
                    "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (rid,)).fetchall()]
                duration = float(reel["duration"]) if reel.get("duration") is not None else 0.0
                jobs_list.append({
                    "reel_id": rid, "file_id": file_id, "duration": duration,
                    "items": items, "question": question, "ref": f"rewatch:reel:{rid}",
                })
            all_results: list[dict] = []
            if jobs_list:
                replies, budget_stop = _run_reel_jobs(jobs_list, client, governor, jobs)
                if budget_stop:
                    stopped["flag"] = True
                for job in jobs_list:
                    rid = int(job["reel_id"])
                    reply = replies.get(rid)
                    if reply is None:
                        continue
                    _accumulate(totals, reply)
                    hits = _hits_cleaned(reply, job["items"])
                    for h in hits:
                        if int(h["seq"]) < 0:
                            continue
                        clip_row = conn.execute(
                            "SELECT path, relpath, duration, skip_reason FROM clips WHERE id=?",
                            (int(h["clip_id"]),)).fetchone()
                        if clip_row is not None and (clip_row["skip_reason"] if hasattr(clip_row, "keys") else clip_row[3]) is not None:
                            continue  # outside the owner's scope: never shown
                        if clip_row is None:
                            path_val = None
                            relpath_val = ""
                            duration_val = None
                        else:
                            try:
                                path_val = clip_row["path"]
                            except Exception:
                                path_val = clip_row[0]
                            try:
                                relpath_val = clip_row["relpath"]
                            except Exception:
                                relpath_val = clip_row[1]
                            try:
                                duration_val = clip_row["duration"]
                            except Exception:
                                duration_val = clip_row[2]
                        all_results.append({
                            "rank": 0,
                            "source": "rewatch",
                            "verified": True,
                            "kind": "moment",
                            "text": h["text"],
                            "why": "",
                            "clip_id": int(h["clip_id"]),
                            "path": path_val,
                            "relpath": relpath_val,
                            "duration": duration_val,
                            "src_time": float(h["src_time"]),
                            "reel_id": rid,
                            "seq": int(h["seq"]),
                            "reel_time": float(h["reel_time"]),
                        })
            all_results = sorted(all_results, key=lambda r: (int(r["reel_id"]), float(r["reel_time"])))
            # 4. Judge if needed
            if len(all_results) > top:
                # Build candidates with summary from logs
                cand_for_judge: list[dict] = []
                for r in all_results:
                    lrow = conn.execute(
                        "SELECT summary FROM logs WHERE reel_id=? AND seq=?",
                        (int(r["reel_id"]), int(r["seq"]))).fetchone()
                    summary = ""
                    if lrow is not None:
                        try:
                            summary = lrow["summary"] or ""
                        except Exception:
                            summary = lrow[0] or ""
                    cand_for_judge.append({**r, "summary": summary})
                judge_text = prompts.judge_prompt(question, cand_for_judge, top)
                jreply = do_text("judge", judge_text, prompts.JUDGE_SCHEMA, prompts.JUDGE_NAME, 1200, "dailies-judge")
                kept = _parse_judge(jreply, cand_for_judge, top)
                final: list[dict] = []
                for cand, why in kept:
                    # cand is dict that includes summary; strip summary for result
                    final.append({
                        "rank": 0,
                        "source": "rewatch",
                        "verified": True,
                        "kind": cand["kind"],
                        "text": cand["text"],
                        "why": why,
                        "clip_id": int(cand["clip_id"]),
                        "path": cand["path"],
                        "relpath": cand["relpath"],
                        "duration": cand["duration"],
                        "src_time": float(cand["src_time"]),
                        "reel_id": int(cand["reel_id"]),
                        "seq": int(cand["seq"]),
                        "reel_time": float(cand["reel_time"]),
                    })
                all_results = final
            for i, r in enumerate(all_results, start=1):
                r["rank"] = i
            results = all_results

        cost_usd = float(governor.spent()) - spent_before
        seconds = float(time.monotonic() - start)
        result = {
            "answer_id": None,
            "question": question,
            "mode": mode,
            "plan": plan,
            "candidates": int(candidates_count),
            "results": results,
            "calls": int(totals["calls"]),
            "input_tokens": int(totals["input_tokens"]),
            "cached_tokens": int(totals["cached_tokens"]),
            "output_tokens": int(totals["output_tokens"]),
            "cost_usd": float(cost_usd),
            "seconds": float(seconds),
            "stopped_for_budget": bool(stopped["flag"]),
            "needs_confirmation": bool(needs_confirmation),
            "estimate": estimate,
        }
        # Insert answers row (not a price preview)
        cur = conn.execute(
            "INSERT INTO answers (question, mode, result, cost_usd, created_at) VALUES (?,?,?,?,?)",
            (question, mode, "{}", float(cost_usd), db.now()))
        answer_id = int(cur.lastrowid)
        result["answer_id"] = answer_id
        conn.execute(
            "UPDATE answers SET result=? WHERE id=?",
            (json.dumps(result), answer_id))
        conn.commit()
        return result
    finally:
        try:
            conn.close()
        except Exception:
            pass
        if created_governor:
            governor.close()


def _clock(seconds: float) -> str:
    total = int(seconds)
    if total >= 3600:
        h = total // 3600
        rem = total % 3600
        return f"{h}:{rem // 60:02d}:{rem % 60:02d}"
    return "%02d:%02d" % (total // 60, total % 60)


def format_answer(result: dict) -> str:
    cost = float(result.get("cost_usd") or 0.0)
    calls = int(result.get("calls") or 0)
    input_tokens = int(result.get("input_tokens") or 0)
    cached_tokens = int(result.get("cached_tokens") or 0)
    pct = round(100 * cached_tokens / input_tokens) if input_tokens else 0
    question = result.get("question", "")
    answer_id = result.get("answer_id")
    lines = [f'ask #{answer_id}: "{question}"  ${cost:.4f} · {calls} calls · {pct}% of input from cache']
    if result.get("needs_confirmation"):
        est = result.get("estimate") or {}
        n = est.get("reels", 0)
        cached_usd = float(est.get("cached_usd") or 0.0)
        worst_usd = float(est.get("worst_usd") or 0.0)
        lines.append(
            f"rewatch would put this question to {n} reels: about ${cached_usd:.4f} if cached, "
            f"at most ${worst_usd:.4f}. Re-run with --yes to spend it.")
        return "\n".join(lines)
    results = result.get("results") or []
    if not results:
        lines.append("nothing was found")
    else:
        for r in results:
            verified = r.get("verified")
            if verified is True:
                tag = "[seen]"
            elif verified is None:
                tag = "[index]"
            else:
                tag = "[unconfirmed]"
            rank = r.get("rank")
            relpath = r.get("relpath", "")
            clock = _clock(float(r.get("src_time") or 0.0))
            kind = r.get("kind", "")
            text = r.get("text", "")
            lines.append(f" {rank}. {tag} {relpath} @ {clock}  {kind} — {text}")
        lines.append(f"cut these with: dailies cut --answer {answer_id}")
    return "\n".join(lines)


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("ask", help="Ask questions over logged footage")
    parser.add_argument("question", help="Question in plain words")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--top", type=int, default=12)
    parser.add_argument("--no-verify", action="store_true", dest="no_verify")
    parser.add_argument("--rewatch", action="store_true")
    parser.add_argument("--kinds", dest="kinds", default=None, help="Comma-separated kinds for rewatch")
    parser.add_argument("--max-cost", type=float, default=0.25, dest="max_cost")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--json", action="store_true", dest="json")
    parser.add_argument("--cap", type=float, default=9.0)
    parser.add_argument("--jobs", type=int, default=8)
    parser.set_defaults(func=run)


def run(args) -> int:
    try:
        client = MetaClient()
    except ValueError as exc:
        msg = str(exc) or "MODEL_API_KEY must be set"
        if "MODEL_API_KEY" not in msg:
            msg = f"{msg} (set MODEL_API_KEY)"
        print(f"ask: {msg}", file=sys.stderr)
        return 1
    work = getattr(args, "work")
    cap = getattr(args, "cap", 9.0)
    cap = float(cap) if cap is not None else 9.0
    governor = Governor(work, cap)
    try:
        question = getattr(args, "question")
        kinds_raw = getattr(args, "kinds", None)
        if kinds_raw is None:
            rewatch_kinds = None
        elif isinstance(kinds_raw, str):
            rewatch_kinds = [k.strip() for k in kinds_raw.split(",") if k.strip()]
            if not rewatch_kinds:
                rewatch_kinds = None
        elif isinstance(kinds_raw, (list, tuple)):
            rewatch_kinds = list(kinds_raw)
        else:
            rewatch_kinds = None
        result = ask(
            work,
            question,
            client=client,
            governor=governor,
            cap_usd=cap,
            top=getattr(args, "top", 12) if getattr(args, "top", None) is not None else 12,
            verify=not bool(getattr(args, "no_verify", False)),
            rewatch=bool(getattr(args, "rewatch", False)),
            rewatch_kinds=rewatch_kinds,
            max_cost=getattr(args, "max_cost", 0.25) if getattr(args, "max_cost", None) is not None else 0.25,
            yes=bool(getattr(args, "yes", False)),
            jobs=getattr(args, "jobs", 8) if getattr(args, "jobs", None) is not None else 8,
        )
    finally:
        governor.close()
    if bool(getattr(args, "json", False)):
        print(json.dumps(result, indent=1))
    else:
        print(format_answer(result))
    if result.get("needs_confirmation"):
        return 2
    return 0
