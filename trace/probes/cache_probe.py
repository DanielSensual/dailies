import json, os, sys
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies.meta import MetaClient
from dailies.governor import Governor
WORK, OUT = sys.argv[1], sys.argv[2]
uploads = json.load(open(os.path.join(OUT, "uploads.json")))
gov = Governor(WORK, cap_usd=0.25); client = MetaClient()
fid = uploads["1"]; key = "dailies-bakeoff-r1"
ANSWER = {"type": "object", "additionalProperties": False, "required": ["hits"], "properties": {"hits": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["tc", "what"], "properties": {"tc": {"type": "string"}, "what": {"type": "string"}}}}}}
def go(label, text, effort, schema, name="result"):
    rid = gov.reserve("bakeoff", "cache:" + label, est_input_tokens=9000, max_output_tokens=1500)
    r = client.respond([{"type": "input_file", "file_id": fid}, {"type": "input_text", "text": text}], max_output_tokens=1500, effort=effort, schema=schema, schema_name=name, cache_key=key)
    c = gov.settle(rid, r["usage"], response_id=r["id"], latency=r["latency"]); u = r["usage"]
    print(f"{label:44s} in={u['input_tokens']} cached={u['input_tokens_details']['cached_tokens']} out={u['output_tokens']} ${c:.5f} | {r['text'][:110]!r}")
Q1 = "Using the burned-in clock (MM:SS), list every moment where two people are dancing close together. Return JSON {\"hits\": [{\"tc\", \"what\"}]}."
Q2 = "Using the burned-in clock (MM:SS), list every moment where the camera moves quickly. Return JSON {\"hits\": [{\"tc\", \"what\"}]}."
Q3 = "Using the burned-in clock (MM:SS), list every moment where water or a pool is visible. Return JSON {\"hits\": [{\"tc\", \"what\"}]}."
go("A minimal, schema ANSWER, q1", Q1, "minimal", ANSWER, "answer")
go("B minimal, schema ANSWER, q2 (same schema)", Q2, "minimal", ANSWER, "answer")
go("C minimal, no schema, q3", Q3, "minimal", None)
go("D minimal, no schema, q1", Q1, "minimal", None)
go("E low, schema ANSWER, q2", Q2, "low", ANSWER, "answer")
go("F low, schema ANSWER, q3", Q3, "low", ANSWER, "answer")
print("spent", round(gov.spent(), 5)); gov.close()
