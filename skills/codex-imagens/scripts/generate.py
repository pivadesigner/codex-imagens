#!/usr/bin/env python3
"""Generate images through the native image tool of the Codex CLI, using your ChatGPT login (no API key, no API cost).

One image:
    python generate.py "a red fox in the snow, watercolor" -o out/fox.png [--aspect 2:3] [-i ref.png ...]

Many images in parallel:
    python generate.py --batch jobs.json [--parallel 4] [--only id1,id2] [--overwrite]

jobs.json is a list of jobs:
    [{"id": "fox", "out": "out/fox.png", "prompt": "...", "aspect": "2:3", "quality": "high", "refs": ["ref.png"]}]
    Only "prompt" and "out" are required. Relative paths are resolved against the folder of jobs.json.

Exit codes: 0 all ok · 1 some image failed · 2 ChatGPT/Codex usage limit reached (batch stopped) · 3 setup problem
(Codex CLI missing or not logged in with ChatGPT).
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ASPECTS = {"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9"}
PNG_SIG = b"\x89PNG\r\n\x1a\n"
TIMEOUT = 15 * 60
LIMIT_WORDS = ("usage limit", "rate limit", "rate_limit", "quota", "limit reached", "too many requests",
               "try again later", "insufficient_quota")
BLOCK_WORDS = ("moderation_blocked", "content_policy", "safety system", "rejected by the safety")
LOGIN_WORDS = ("not logged in", "please log in", "codex login", "unauthorized", "401")

LIMIT_HIT = threading.Event()
PRINT_LOCK = threading.Lock()

BRIEF = (
    "Generate exactly ONE image with the native image generation tool (image_gen / image_generation), "
    "using the existing ChatGPT login. Do not use API scripts, API keys or any other provider. "
    "The visual brief below is complete: do not research, browse, read files or memories, delegate, "
    "or ask follow-up questions. Use the attached images exactly as the brief describes. "
    "Make one image-tool call and stop. Do not write, copy or edit files. "
    "If the image tool is unavailable or fails, say so and stop.\n\n"
)


def log(*parts):
    with PRINT_LOCK:
        print(*parts, flush=True)


# ---------- setup ----------------------------------------------------------------------------------------------------

def find_codex():
    for name in ("codex", "codex.cmd", "codex.exe"):
        path = shutil.which(name)
        if path:
            return path
    candidates = [
        Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
        Path("/Applications/Codex.app/Contents/Resources/codex"),
    ]
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "npm" / "codex.cmd")
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def clean_env():
    env = os.environ.copy()
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
        env.pop(key, None)  # force the ChatGPT login, never an API key
    return env


def check_login(codex):
    r = subprocess.run([codex, "login", "status"], env=clean_env(), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    status = (r.stdout + "\n" + r.stderr).lower()
    return r.returncode == 0 and "chatgpt" in status


# ---------- images ---------------------------------------------------------------------------------------------------

def pil():
    try:
        from PIL import Image
        return Image
    except ImportError:
        return None


def prepare_ref(path, tmp):
    """Codex attaches PNG/JPEG reliably; anything else (webp, gif, bmp...) is converted to PNG first."""
    if path.suffix.lower() in (".png", ".jpg", ".jpeg"):
        return path
    Image = pil()
    if not Image:
        raise RuntimeError(f"reference {path.name} is not PNG/JPEG; install Pillow (pip install pillow) to convert it")
    target = Path(tmp) / (path.stem + ".png")
    Image.open(path).convert("RGB").save(target)
    return target


def crop_to_aspect(src, dst, aspect):
    """Center-crop to the exact aspect ratio (the tool returns its nearest native size)."""
    Image = pil()
    if not Image:
        shutil.copyfile(src, dst)
        return "copied as-is (install Pillow for exact aspect cropping)"
    im = Image.open(src)
    a, b = (int(x) for x in aspect.split(":"))
    ratio = a / b
    w, h = im.size
    if abs(w / h - ratio) > 0.01:
        if w / h > ratio:
            nw = round(h * ratio)
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        else:
            nh = round(w / ratio)
            im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    im.save(dst, "PNG")
    return f"{im.size[0]}x{im.size[1]}"


def find_generated(text, started):
    """The image tool saves into <CODEX_HOME>/generated_images/<thread_id>/. The thread id comes from --json output."""
    root = codex_home() / "generated_images"
    for tid in dict.fromkeys(re.findall(r'"thread_id"\s*:\s*"([^"]+)"', text)):
        files = sorted(glob.glob(str(root / tid / "*.png")), key=os.path.getmtime)
        if files:
            return Path(files[-1])
    # Older CLIs may print the saved path directly.
    for m in re.findall(r'([A-Za-z]:[\\/][^"\s]+?\.png|/[^"\s]+?\.png)', text.replace("\\\\", "\\")):
        p = Path(m)
        if p.is_file() and p.stat().st_mtime >= started - 1:
            return p
    return None


def backup(out):
    old = out.parent / "_old"
    old.mkdir(exist_ok=True)
    shutil.copy2(out, old / f"{time.strftime('%Y%m%d-%H%M%S')}_{out.name}")


def generate(job, codex, overwrite=False, retries=3):
    jid, out = job["id"], job["out"]
    if out.exists() and not overwrite:
        return {"id": jid, "status": "skipped", "msg": "already exists (use --overwrite)"}
    if LIMIT_HIT.is_set():
        return {"id": jid, "status": "error", "msg": "not started: usage limit reached"}
    aspect, quality = job["aspect"], job["quality"]
    shape = "portrait" if int(aspect.split(":")[1]) > int(aspect.split(":")[0]) else \
        "landscape" if int(aspect.split(":")[0]) > int(aspect.split(":")[1]) else "square"
    detail = "maximum detail, crisp and perfectly legible text" if quality == "high" else "good detail"
    brief = (BRIEF + f"FORMAT: {shape}, aspect ratio {aspect}, {detail}. "
             "Keep every important element (text, faces, logos) inside the central safe area.\n\n"
             "VISUAL BRIEF:\n" + job["prompt"])
    msg = ""
    for attempt in range(1, retries + 1):
        started = time.time()
        tmp = tempfile.mkdtemp(prefix="codex-img-")
        try:
            cmd = [codex, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-C", tmp,
                   "-c", 'model_provider="openai"', "-c", f'model_reasoning_effort="{job["reasoning"]}"']
            if job.get("model"):
                cmd += ["--model", job["model"]]
            for ref in job["refs"]:
                cmd += ["-i", str(prepare_ref(ref, tmp))]
            cmd += ["--", "-"]  # "--" stops the variadic -i from eating the stdin marker
            try:
                r = subprocess.run(cmd, input=brief, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", env=clean_env(), timeout=TIMEOUT)
                text = r.stdout + "\n" + r.stderr
            except subprocess.TimeoutExpired:
                msg = f"timed out after {TIMEOUT // 60} min"
                continue
            img = find_generated(text, started)
            if img:
                with open(img, "rb") as f:
                    if f.read(8) != PNG_SIG:
                        msg = "tool output is not a PNG"
                        continue
                out.parent.mkdir(parents=True, exist_ok=True)
                if out.exists():
                    backup(out)
                part = out.with_suffix(".part.png")
                size = crop_to_aspect(img, part, aspect)
                os.replace(part, out)  # never leaves a half-written file at the final path
                return {"id": jid, "status": "ok", "seconds": round(time.time() - started), "size": size,
                        "attempts": attempt, "out": str(out)}
            low = text.lower()
            if any(k in low for k in LIMIT_WORDS):
                LIMIT_HIT.set()
                return {"id": jid, "status": "error", "msg": "USAGE LIMIT: " + text.strip()[-200:]}
            if any(k in low for k in BLOCK_WORDS):
                return {"id": jid, "status": "error",
                        "msg": "blocked by moderation; rephrase the prompt (sensitive or ambiguous words)"}
            if any(k in low for k in LOGIN_WORDS) and r.returncode:
                return {"id": jid, "status": "error", "msg": "Codex is not logged in with ChatGPT (run: codex login)"}
            msg = text.strip()[-300:] or f"codex exited with code {r.returncode} and no image"
        except Exception as e:  # bad reference, disk error...
            return {"id": jid, "status": "error", "msg": str(e)[:300]}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)  # Windows may still hold a lock: never fail because of cleanup
        time.sleep(5 * attempt)
    return {"id": jid, "status": "error", "msg": msg, "attempts": retries}


# ---------- jobs -----------------------------------------------------------------------------------------------------

def normalize(raw, base, defaults, n):
    if not raw.get("prompt") or not raw.get("out"):
        raise ValueError(f"job #{n}: 'prompt' and 'out' are required")
    out = Path(raw["out"]).expanduser()
    out = (out if out.is_absolute() else base / out).resolve()
    if out.suffix.lower() != ".png":
        raise ValueError(f"job #{n}: output must end in .png ({out.name})")
    aspect = str(raw.get("aspect") or raw.get("aspecto") or defaults["aspect"])
    if aspect not in ASPECTS:
        raise ValueError(f"job #{n}: aspect {aspect} not supported ({', '.join(sorted(ASPECTS))})")
    refs = []
    for ref in raw.get("refs") or []:
        p = Path(ref).expanduser()
        p = (p if p.is_absolute() else base / p).resolve()
        if not p.is_file():
            raise ValueError(f"job #{n}: reference not found: {p}")
        refs.append(p)
    return {"id": str(raw.get("id") or raw.get("item") or out.stem), "out": out, "prompt": raw["prompt"],
            "aspect": aspect, "quality": raw.get("quality") or defaults["quality"], "refs": refs,
            "reasoning": defaults["reasoning"], "model": defaults["model"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompt", nargs="?", help="image brief (single-image mode)")
    ap.add_argument("-o", "--out", help="output .png (single-image mode)")
    ap.add_argument("-i", "--image", action="append", default=[], help="reference image (repeatable)")
    ap.add_argument("--batch", help="JSON file with a list of jobs")
    ap.add_argument("--only", help="batch: comma-separated job ids to run")
    ap.add_argument("--parallel", type=int, default=4, help="batch: images at the same time (default 4)")
    ap.add_argument("--aspect", default="1:1", help="default aspect ratio (default 1:1)")
    ap.add_argument("--quality", default="high", choices=("high", "medium"), help="detail hint (default high)")
    ap.add_argument("--overwrite", action="store_true", help="replace existing files (old copy goes to _old/)")
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--reasoning", default="low", choices=("low", "medium", "high"), help="Codex agent effort")
    ap.add_argument("--model", help="Codex agent model (not the image model)")
    a = ap.parse_args()

    defaults = {"aspect": a.aspect, "quality": a.quality, "reasoning": a.reasoning, "model": a.model}
    try:
        if a.batch:
            bf = Path(a.batch).expanduser().resolve()
            data = json.loads(bf.read_text(encoding="utf-8-sig"))
            data = data.get("jobs", data) if isinstance(data, dict) else data
            jobs = [normalize(j, bf.parent, defaults, n) for n, j in enumerate(data, 1)]
            if a.only:
                keep = {x.strip() for x in a.only.split(",")}
                jobs = [j for j in jobs if j["id"] in keep]
            logfile = bf.with_suffix(".log.jsonl")
        else:
            if not a.prompt or not a.out:
                ap.error("give a prompt and -o OUT.png, or --batch jobs.json")
            jobs = [normalize({"prompt": a.prompt, "out": a.out, "refs": a.image}, Path.cwd(), defaults, 1)]
            logfile = None
    except (ValueError, json.JSONDecodeError, OSError) as e:
        log("ERROR", e)
        return 3
    if not jobs:
        log("nothing to do")
        return 0
    outs = [str(j["out"]).lower() for j in jobs]
    if len(set(outs)) != len(outs):
        log("ERROR two jobs write to the same output file")
        return 3

    codex = find_codex()
    if not codex:
        log("ERROR Codex CLI not found. Install it (npm i -g @openai/codex) and run: codex login")
        return 3
    if not check_login(codex):
        log("ERROR Codex is not logged in with ChatGPT. Run: codex login  (choose 'Sign in with ChatGPT')")
        return 3

    log(f"{len(jobs)} image(s), {min(a.parallel, len(jobs))} at a time")
    ok = err = 0
    lf = open(logfile, "a", encoding="utf-8") if logfile else None
    with ThreadPoolExecutor(max(1, a.parallel)) as ex:
        for res in ex.map(lambda j: generate(j, codex, a.overwrite, a.retries), jobs):
            ok += res["status"] == "ok"
            err += res["status"] == "error"
            extra = f'{res.get("seconds", "")}s {res.get("size", "")}' if res["status"] == "ok" else res.get("msg", "")
            log(res["status"].upper(), res["id"], extra)
            if lf:
                lf.write(json.dumps({**res, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
                lf.flush()
    if lf:
        lf.close()
    log(f"\n{ok} ok, {err} failed")
    if LIMIT_HIT.is_set():
        log("Usage limit of your ChatGPT plan reached: the batch stopped. Wait for the limit to reset and run again "
            "(finished images are skipped).")
        return 2
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())
