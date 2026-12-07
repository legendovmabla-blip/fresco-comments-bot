#!/usr/bin/env python3
# Комментарии канала «База по Фреско» (облачная версия, GitHub Actions).
#   comments.py context <ID или ссылка> | new [--count] | reply <id> <файл> | skip <id> [причина] | log [N]
# Ключи YouTube только из переменных окружения: YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN.
# Состояние: state.json, журнал: replies.log, тексты роликов: transcripts.json (всё рядом со скриптом).
import datetime, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

D = Path(__file__).resolve().parent
STATE, LOG, TR = D / "state.json", D / "replies.log", D / "transcripts.json"
CHANNEL_ID = "UCtP2pVgmRSPgABkQF6mjpbA"
Y = "https://www.googleapis.com/youtube/v3/"
UTC = datetime.timezone.utc
DAY_LIMIT, PER_PERSON_THREAD, MAX_AGE_DAYS = 60, 2, 14

def now(): return datetime.datetime.now(UTC)

def access_token():
    data = urllib.parse.urlencode({"client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=data), timeout=60) as r:
            return json.loads(r.read())["access_token"]
    except urllib.error.HTTPError as e:
        sys.exit(f"Доступ к YouTube отозван или истёк (HTTP {e.code}). Нужно заново войти и обновить секрет YT_REFRESH_TOKEN")

def api(method, url, at, body=None, tries=4):
    for n in range(tries):
        r = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
            headers={"Authorization": f"Bearer {at}", "Content-Type": "application/json; charset=UTF-8"})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                raw = resp.read(); return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            txt = e.read().decode()[:500]
            if e.code >= 500 and n < tries - 1: time.sleep(3 * (n + 1)); continue
            if "quotaExceeded" in txt: sys.exit("Дневной лимит YouTube API исчерпан")
            raise RuntimeError(f"YouTube API {e.code}: {txt}")
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if n == tries - 1: raise
            time.sleep(3 * (n + 1))

def load():
    s = json.loads(STATE.read_text()) if STATE.exists() else {}
    s.setdefault("handled", {}); s.setdefault("replied", []); return s
def save(s): STATE.write_text(json.dumps(s, ensure_ascii=False, indent=1))

def vid_of(x):
    m = re.search(r"(?:shorts/|v=|youtu\.be/)([\w-]{11})", x)
    return m.group(1) if m else x.strip()

def context(vid):
    vid = vid_of(vid); out = {"video_id": vid, "url": f"https://youtube.com/shorts/{vid}"}
    info = (json.loads(TR.read_text()) if TR.exists() else {}).get(vid)
    if info and info.get("transcript"):
        out.update({k: v for k, v in info.items() if v})
    else:
        out["title"] = (info or {}).get("title")
        if not out["title"]:
            try:
                o = json.load(urllib.request.urlopen(f"https://www.youtube.com/oembed?url=https://www.youtube.com/shorts/{vid}&format=json", timeout=20))
                out["title"] = o["title"]
            except Exception: pass
        out["transcript"] = None
        out["warning"] = "текста речи нет: отвечай осторожно, только по названию, коротко и без пересказа ролика"
    return out

def fetch_threads(at):
    url = Y + f"commentThreads?part=snippet,replies&allThreadsRelatedToChannelId={CHANNEL_ID}&maxResults=100&order=time"
    tok, threads, old = None, [], now() - datetime.timedelta(days=MAX_AGE_DAYS)
    for _ in range(3):
        r = api("GET", url + (f"&pageToken={tok}" if tok else ""), at)
        threads += r.get("items", [])
        tok = r.get("nextPageToken")
        last = threads[-1]["snippet"]["topLevelComment"]["snippet"]["publishedAt"] if threads else None
        if not tok or (last and datetime.datetime.fromisoformat(last.replace("Z", "+00:00")) < old): break
    return threads

def all_replies(th, at):
    reps = th.get("replies", {}).get("comments", [])
    if th["snippet"].get("totalReplyCount", 0) > len(reps):
        reps = api("GET", Y + f"comments?part=snippet&parentId={th['id']}&maxResults=100", at).get("items", [])
    return sorted(reps, key=lambda c: c["snippet"]["publishedAt"])

def is_mine(c): return c["snippet"].get("authorChannelId", {}).get("value") == CHANNEL_ID

def c2d(c, kind):
    s = c["snippet"]
    return {"comment_id": c["id"], "kind": kind, "author": s.get("authorDisplayName"),
            "text": s.get("textOriginal") or s.get("textDisplay"), "published": s.get("publishedAt"), "likes": s.get("likeCount", 0)}

def new():
    s, at = load(), access_token(); old = now() - datetime.timedelta(days=MAX_AGE_DAYS); res = []
    for th in fetch_threads(at):
        top = th["snippet"]["topLevelComment"]; vid = th["snippet"].get("videoId")
        if datetime.datetime.fromisoformat(top["snippet"]["publishedAt"].replace("Z", "+00:00")) < old: continue
        reps = all_replies(th, at) if th["snippet"].get("totalReplyCount") else []
        thread = [top] + reps
        mine_idx = [i for i, c in enumerate(thread) if is_mine(c)]
        todo = []
        if not is_mine(top):
            if not mine_idx and top["id"] not in s["handled"]: todo.append(c2d(top, "top"))
        if mine_idx or is_mine(top):
            first_mine = mine_idx[0] if mine_idx else 0
            for i, c in enumerate(thread[1:], 1):
                if i <= first_mine or is_mine(c) or c["id"] in s["handled"]: continue
                if any(is_mine(x) for x in thread[i + 1:]): continue
                a = c["snippet"].get("authorChannelId", {}).get("value")
                n = sum(1 for r in s["replied"] if r.get("thread") == th["id"] and r.get("to_channel") == a)
                if n >= PER_PERSON_THREAD: continue
                todo.append(c2d(c, "reply"))
        if not todo: continue
        res.append({"thread_id": th["id"], "video": context(vid),
                    "thread_so_far": [{"author": c["snippet"].get("authorDisplayName"), "is_channel": is_mine(c),
                                       "text": c["snippet"].get("textOriginal")} for c in thread],
                    "to_answer": todo})
    return res

def replied_today(s):
    d = now().date().isoformat(); return sum(1 for r in s["replied"] if r["at"].startswith(d))

def reply(cid, path):
    s = load()
    if replied_today(s) >= DAY_LIMIT: sys.exit(f"лимит {DAY_LIMIT} ответов в сутки исчерпан")
    cap = int(os.environ.get("MAX_REPLIES_THIS_RUN", "0") or 0)       # лимит на один запуск (для проб)
    rid = os.environ.get("GITHUB_RUN_ID", "local")
    if s.get("run_id") != rid: s["run_id"], s["run_replies"] = rid, 0
    if cap and s.get("run_replies", 0) >= cap: sys.exit(f"лимит {cap} ответов на этот запуск исчерпан")
    text = Path(path).read_text().strip()
    if not text: sys.exit("пустой текст")
    if "—" in text: sys.exit("в тексте длинное тире (—): перепиши без него")
    at = access_token()
    c = api("GET", Y + f"comments?part=snippet&id={cid}", at)["items"][0]["snippet"]
    parent = c.get("parentId") or cid
    if c.get("parentId"): text = f"@{c.get('authorDisplayName','').lstrip('@')} {text}"
    try: vid = api("GET", Y + f"commentThreads?part=snippet&id={parent}", at)["items"][0]["snippet"]["videoId"]
    except Exception: vid = ""
    r = api("POST", Y + "comments?part=snippet", at, {"snippet": {"parentId": parent, "textOriginal": text}})
    s["handled"][cid] = "replied"; s["run_replies"] = s.get("run_replies", 0) + 1
    s["replied"].append({"at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "comment": cid, "thread": parent,
                         "to_channel": c.get("authorChannelId", {}).get("value"), "reply_id": r["id"]})
    save(s)
    with open(LOG, "a") as f:
        f.write(f"{now():%Y-%m-%d %H:%M} | https://youtube.com/watch?v={vid}&lc={cid} | {c.get('authorDisplayName')}: {c.get('textOriginal','')[:200]!r}\n    → {text}\n")
    print(f"ответ опубликован: {r['id']}")

def skip(cid, why="skip"):
    s = load(); s["handled"][cid] = why; save(s); print(f"пропущен: {cid} ({why})")

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: sys.exit(__doc__ or "см. начало файла")
    if a[0] == "context": print(json.dumps(context(a[1]), ensure_ascii=False, indent=1))
    elif a[0] == "new":
        r = new()
        if "--count" in a: print(sum(len(x["to_answer"]) for x in r))
        else: print(json.dumps(r, ensure_ascii=False, indent=1) if r else "новых комментариев нет")
    elif a[0] == "reset-run":
        s = load(); s["run_replies"] = 0; save(s)
    elif a[0] == "reply": reply(a[1], a[2])
    elif a[0] == "skip": skip(a[1], " ".join(a[2:]) or "skip")
    elif a[0] == "log":
        n = int(a[1]) if len(a) > 1 else 20
        print("".join(LOG.read_text().splitlines(True)[-n * 2:]) if LOG.exists() else "ответов пока нет")
    else: sys.exit("неизвестная команда")
