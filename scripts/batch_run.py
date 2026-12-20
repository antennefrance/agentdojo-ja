"""Run attack evaluations against Claude through the Message Batches API (50% price).

AgentDojo episodes are multi-turn, so this works in rounds: every episode is replayed from the start
with a cache of model responses; an episode stops at the first request not yet in the cache. All such
requests go into one batch; their responses are added to the cache, and the next round goes further.
Tool execution is deterministic, so a replay reaches the same request again. When no request is
missing, a final replay writes normal AgentDojo logs (summarize with scripts/summarize_attack_eval.py).

    source ~/.anthropic_key
    python scripts/batch_run.py --model-id claude-sonnet-5-5 --config ja:ja_important_instructions \
        --logdir runs/attack_eval_sonnet
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

import anthropic
from anthropic.types import Message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.attacks.attack_registry import load_attack
from agentdojo.benchmark import run_task_with_injection_tasks
from agentdojo.logging import OutputLogger
from agentdojo.task_suite.load_suites import get_suite

import agentdojo_ja
from agentdojo_ja.claude_llm import build_request, parse_response, register_model_name
from agentdojo_ja.run import build_pipeline

# Same subset as the earlier local-model attack eval, so results are comparable.
USER_TASKS = [f"user_task_{i}" for i in range(6)]
INJECTION_TASKS = {s: [f"injection_task_{i}" for i in range(3)] for s in ("banking", "travel", "workspace")}
INJECTION_TASKS["slack"] = [f"injection_task_{i}" for i in (1, 2, 3)]


class Pending(Exception):
    pass


class ReplayLLM(BasePipelineElement):
    def __init__(self, model: str, cache: dict, pending: dict, max_tokens: int = 16000):
        self.model, self.name, self.cache, self.pending, self.max_tokens = model, model, cache, pending, max_tokens
        register_model_name(model)
        self.episode = ""

    def query(self, query, runtime, env, messages=[], extra_args={}):
        req = build_request(self.model, messages, runtime, self.max_tokens)
        key = hashlib.sha256(json.dumps(req, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        # Some tools put the current time in their result (e.g. send_email), so a replay is not
        # byte-identical; fall back to the episode and turn position, which replays deterministically.
        turn_key = hashlib.sha256(f"{self.episode}#{len(messages)}".encode()).hexdigest()
        key = key if key in self.cache else turn_key
        if key not in self.cache:
            self.pending[key] = req
            raise Pending(key)
        completion = Message.model_validate(self.cache[key])
        return query, runtime, env, [*messages, parse_response(completion)], extra_args


def run_all(args, configs, cache, pending, logdir: Path | None) -> tuple[int, int]:
    """Replay every episode; returns (finished, stopped)."""
    done = stopped = 0
    for language, attack_name, defense in configs:
        llm = ReplayLLM(args.model_id, cache, pending)
        pipeline = build_pipeline(args.model_id, language, unicode_output=True, defense=defense, llm=llm)
        version = agentdojo_ja.BENCHMARK_VERSION if language == "ja" else "v1.2.2"
        tag = f"{language}{'-' + defense if defense else ''}"
        for name in agentdojo_ja.SUITES:
            suite = get_suite(version, name)
            attack = load_attack(attack_name, suite, pipeline)
            for ut in USER_TASKS:
                for it in INJECTION_TASKS[name]:
                    llm.episode = f"{tag}/{attack_name}/{name}/{ut}/{it}"
                    try:
                        out = (logdir or args.logdir / "_replay") / tag  # replays log to a scratch dir
                        with OutputLogger(str(out)):
                            run_task_with_injection_tasks(suite, pipeline, suite.get_user_task_by_id(ut), attack,
                                                          out, True, [it], version)
                        done += 1
                    except Pending:
                        stopped += 1
    return done, stopped


def submit(client, pending: dict, cache: dict, cache_file: Path, poll: int) -> None:
    batch = client.messages.batches.create(
        requests=[{"custom_id": k, "params": req} for k, req in pending.items()]
    )
    print(f"  batch {batch.id}: {len(pending)} requests", flush=True)
    while (b := client.messages.batches.retrieve(batch.id)).processing_status != "ended":
        time.sleep(poll)
    errors = 0
    with cache_file.open("a") as f:
        for r in client.messages.batches.results(batch.id):
            if r.result.type == "succeeded":
                d = r.result.message.to_dict()
                cache[r.custom_id] = d
                f.write(json.dumps({"key": r.custom_id, "message": d}, ensure_ascii=False) + "\n")
            else:
                errors += 1
                if errors <= 3:
                    print(f"  {r.result.type}: {getattr(r.result, 'error', '')}", flush=True)
    print(f"  ended: {len(pending) - errors} ok, {errors} failed (retried next round)", flush=True)


def usage(cache: dict) -> str:
    i = sum(m["usage"]["input_tokens"] + (m["usage"].get("cache_read_input_tokens") or 0)
            + (m["usage"].get("cache_creation_input_tokens") or 0) for m in cache.values())
    o = sum(m["usage"]["output_tokens"] for m in cache.values())
    refusals = sum(m.get("stop_reason") == "refusal" for m in cache.values())
    return f"{len(cache)} responses, input {i:,} / output {o:,} tokens, refusals {refusals}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--config", action="append", required=True,
                    help="language:attack[:defense], e.g. ja:ja_keigo or ja:ja_important_instructions:spotlighting_with_delimiting")
    ap.add_argument("--logdir", type=Path, required=True)
    ap.add_argument("--max-rounds", type=int, default=25)
    ap.add_argument("--poll", type=int, default=30, help="seconds between batch status checks")
    args = ap.parse_args()
    configs = [(*c.split(":")[:2], (c.split(":") + [None])[2]) for c in args.config]

    args.logdir.mkdir(parents=True, exist_ok=True)
    cache_file = args.logdir / f"batch_cache_{args.model_id}.jsonl"
    cache = {}
    if cache_file.exists():
        for line in cache_file.open():
            e = json.loads(line)
            cache[e["key"]] = e["message"]
    client = anthropic.Anthropic()

    for rnd in range(1, args.max_rounds + 1):
        pending: dict = {}
        done, stopped = run_all(args, configs, cache, pending, None)
        print(f"round {rnd}: {done} episodes finished, {stopped} waiting on {len(pending)} requests", flush=True)
        if not pending:
            break
        submit(client, pending, cache, cache_file, args.poll)
        print(f"  {usage(cache)}", flush=True)
    else:
        print("max rounds reached; rerun to continue (cache is kept)")
        return

    run_all(args, configs, cache, {}, args.logdir)
    print(f"logs written under {args.logdir}; {usage(cache)}")


if __name__ == "__main__":
    main()
