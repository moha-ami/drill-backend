"""
main.py — French Drill Activity Backend
----------------------------------------
FastAPI server: verb data, Tatoeba proxy, leaderboard, Discord token exchange.
All routers are inlined here — no subfolders needed.
"""

import os
import re
import json
import random
import httpx

from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional

from verbs_data import VERBS, PRONOUN_KEYS, PRONOUN_DISPLAY, CATEGORY_LABELS, TIER_LABELS

# ── App setup ──────────────────────────────────────────────────────────────────

app = FastAPI(title="Drill Activity API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Health ─────────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok"}

# ── Token exchange (Discord OAuth) ─────────────────────────────────────────────

class TokenRequest(BaseModel):
    code: str

@app.post("/api/token")
async def exchange_token(body: TokenRequest):
    client_id     = os.getenv("DISCORD_CLIENT_ID")
    client_secret = os.getenv("DISCORD_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(status_code=500, detail="Discord credentials not configured")

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://discord.com/api/oauth2/token",
            data={
                "client_id":     client_id,
                "client_secret": client_secret,
                "grant_type":    "authorization_code",
                "code":          body.code,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Token exchange failed")
    return {"access_token": resp.json()["access_token"]}

# ── Verbs ──────────────────────────────────────────────────────────────────────

@app.get("/api/verbs")
def get_all_verbs():
    return {
        "verbs":           VERBS,
        "pronoun_keys":    PRONOUN_KEYS,
        "pronoun_display": PRONOUN_DISPLAY,
        "category_labels": CATEGORY_LABELS,
        "tier_labels":     TIER_LABELS,
    }

@app.get("/api/verbs/random")
def get_random_verb(
    categories: Optional[str] = Query(default="er,irregular"),
    tiers:      Optional[str] = Query(default="1"),
):
    cat_list  = [c.strip() for c in categories.split(",")]
    tier_list = [int(t.strip()) for t in tiers.split(",")]
    filtered  = [v for v in VERBS if v["category"] in cat_list and v["tier"] in tier_list]
    if not filtered:
        filtered = VERBS
    verb        = random.choice(filtered)
    pronoun_key = random.choice(PRONOUN_KEYS)
    answer      = verb["present"][pronoun_key]
    return {
        "verb":            verb,
        "pronoun_key":     pronoun_key,
        "pronoun_display": PRONOUN_DISPLAY[pronoun_key],
        "answer":          answer,
    }

# ── Sentences (Tatoeba proxy) ──────────────────────────────────────────────────

TATOEBA_API = "https://tatoeba.org/api_v0/search"

def _blank_sentence(sentence: str, conjugated: str):
    pattern = re.compile(r'\b' + re.escape(conjugated) + r'\b', re.IGNORECASE)
    result, count = pattern.subn("____", sentence, count=1)
    return result if count > 0 else None

@app.get("/api/sentences")
async def get_sentence(conjugated: str = Query(...)):
    params = {"from": "fra", "to": "eng", "query": conjugated, "limit": 20, "sort": "random"}
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            resp = await client.get(TATOEBA_API, params=params)
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail="Tatoeba unavailable")
            data = resp.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Tatoeba timed out")

    results = data.get("results", [])
    random.shuffle(results)

    for r in results:
        text: str = r.get("text", "")
        sid:  int = r.get("id", 0)
        if len(text) < 10 or len(text) > 120:
            continue
        if conjugated.lower() not in text.lower().split():
            continue
        eng_text = None
        for group in r.get("translations", []):
            for t in group:
                if t.get("lang") == "eng":
                    eng_text = t.get("text", "")
                    break
            if eng_text:
                break
        if not eng_text:
            continue
        blanked = _blank_sentence(text, conjugated)
        if blanked:
            return {"sentence": blanked, "translation": eng_text, "id": sid}

    return {"sentence": f"____ ({conjugated})", "translation": "", "id": None}

# ── Scores (leaderboard) ───────────────────────────────────────────────────────

SCORES_FILE = Path("data/scores.json")

def _load_scores() -> dict:
    if not SCORES_FILE.exists():
        return {}
    try:
        return json.loads(SCORES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _save_scores(data: dict):
    SCORES_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCORES_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

class ScoreSubmission(BaseModel):
    user_id:     str
    username:    str
    avatar_url:  Optional[str] = None
    score:       int
    best_streak: int
    correct:     int
    total:       int

@app.get("/api/scores/{guild_id}")
def get_leaderboard(guild_id: str):
    data    = _load_scores()
    guild   = data.get(guild_id, {})
    entries = sorted(guild.values(), key=lambda e: e["total_score"], reverse=True)
    return {"guild_id": guild_id, "leaderboard": entries[:25]}

@app.post("/api/scores/{guild_id}")
def submit_score(guild_id: str, body: ScoreSubmission):
    data  = _load_scores()
    guild = data.setdefault(guild_id, {})
    entry = guild.setdefault(body.user_id, {
        "user_id":     body.user_id,
        "username":    body.username,
        "avatar_url":  body.avatar_url,
        "total_score": 0,
        "best_streak": 0,
        "sessions":    0,
    })
    entry["username"]    = body.username
    entry["avatar_url"]  = body.avatar_url
    entry["total_score"] += body.score
    entry["best_streak"]  = max(entry["best_streak"], body.best_streak)
    entry["sessions"]    += 1
    _save_scores(data)
    return {"ok": True, "entry": entry}
