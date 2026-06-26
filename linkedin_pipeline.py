#!/usr/bin/env python3
"""
LinkedIn Profile Pipeline
Processes a folder of LinkedIn profiles, calls Claude API, saves to Airtable.
Usage: python linkedin_pipeline.py <profiles_folder>
"""

import os
import sys
import re
import json
import time
import argparse
import requests
from bs4 import BeautifulSoup
import anthropic

# ── credentials ──────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
AIRTABLE_PAT      = os.environ.get("AIRTABLE_PAT", "patHLRINidXSI1otp")
AIRTABLE_BASE_ID  = os.environ.get("AIRTABLE_BASE_ID", "appGfKZpyJYkyELfE")
AIRTABLE_TABLE    = os.environ.get("AIRTABLE_TABLE", "IT Services people")

MODEL             = "claude-sonnet-4-6"
MAX_TOKENS        = 1500
DELAY_SECONDS     = 1.2

# ── Airtable helpers ──────────────────────────────────────────────────────────
AIRTABLE_HEADERS = {
    "Authorization": f"Bearer {AIRTABLE_PAT}",
    "Content-Type": "application/json",
}

REQUIRED_FIELDS = [
    ("LinkedIn URL",      "url"),
    ("Total Experience",  "singleLineText"),
    ("Function",          "singleLineText"),
    ("Companies",         "singleLineText"),
    ("Most Recent Stint", "singleLineText"),
    ("Role",              "multilineText"),
    ("AI Exposure",       "multilineText"),
    ("Verdict",           "multilineText"),
]


def get_table_id() -> str:
    """Resolve table name → table ID via Airtable Metadata API."""
    url = f"https://api.airtable.com/v0/meta/bases/{AIRTABLE_BASE_ID}/tables"
    r = requests.get(url, headers=AIRTABLE_HEADERS, timeout=15)
    r.raise_for_status()
    tables = r.json().get("tables", [])
    for t in tables:
        if t["name"].lower() == AIRTABLE_TABLE.lower():
            return t["id"], {f["name"]: f for f in t.get("fields", [])}
    raise ValueError(f"Table '{AIRTABLE_TABLE}' not found in base {AIRTABLE_BASE_ID}")


def ensure_fields(table_id: str, existing_fields: dict) -> None:
    """Create any missing fields in the Airtable table."""
    url = f"https://api.airtable.com/v0/meta/bases/{AIRTABLE_BASE_ID}/tables/{table_id}/fields"
    existing_lower = {k.lower(): k for k in existing_fields}
    for field_name, field_type in REQUIRED_FIELDS:
        if field_name.lower() in existing_lower:
            continue
        payload = {"name": field_name, "type": field_type}
        r = requests.post(url, headers=AIRTABLE_HEADERS, json=payload, timeout=15)
        if r.status_code in (200, 201):
            print(f"  ✓ Created field: {field_name}")
        else:
            print(f"  ✗ Failed to create field '{field_name}': {r.text}")


def save_to_airtable(table_id: str, record: dict) -> None:
    """Upsert a record into Airtable (create; no dedup by design)."""
    url = f"https://api.airtable.com/v0/{AIRTABLE_BASE_ID}/{table_id}"
    # Clean out None values
    fields = {k: v for k, v in record.items() if v is not None}
    payload = {"fields": fields}
    r = requests.post(url, headers=AIRTABLE_HEADERS, json=payload, timeout=15)
    r.raise_for_status()


# ── HTML → text ───────────────────────────────────────────────────────────────
def extract_text(html: str, max_chars: int) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "iframe"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    # Collapse excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_chars]


def extract_linkedin_url(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    # <link rel="canonical">
    tag = soup.find("link", rel="canonical")
    if tag and tag.get("href", "").startswith("http"):
        return tag["href"]
    # <meta property="og:url">
    tag = soup.find("meta", property="og:url")
    if tag and tag.get("content", "").startswith("http"):
        return tag["content"]
    return ""


# ── file discovery ────────────────────────────────────────────────────────────
def find_html_files(person_dir: str):
    """Return (about_path, experience_path) for a person folder."""
    htmls = [f for f in os.listdir(person_dir) if f.lower().endswith(".html")]
    exp_file = about_file = None
    for f in htmls:
        if re.search(r"experience|details", f, re.IGNORECASE):
            exp_file = os.path.join(person_dir, f)
        else:
            about_file = os.path.join(person_dir, f)
    # Fallback: if only one file, treat as about
    if about_file is None and exp_file is not None:
        about_file, exp_file = exp_file, None
    return about_file, exp_file


# ── Claude call ───────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
You are evaluating LinkedIn profiles for Sanjay Khatri, a VC investor at NTTVC.
Determine if this person can found or play a key role in an AI Services company —
either AI-native services (AI delivers a service) or AI solutions providers (sell AI to enterprises).
You receive:
1. ABOUT SECTION — their self-written bio (already expanded)
2. EXPERIENCE PAGE — full job history from /details/experience/
Produce a profile card in this EXACT format:
**[Full Name]**
**Total Work Experience:** ~X years | **Function:** [Function]
**Companies:** Company A → Company B → Company C
**Most Recent Stint:** Company Name (Mon YYYY – Present/Mon YYYY, ~X yrs Y mos)
**Role There:** Job Title — one sentence on what they actually do
**AI Exposure:** 2-3 sentences. Be specific — name tools, projects, clients, outcomes.
Distinguish: built AI systems (strongest) > delivered AI projects with measurable outcomes >
sold/positioned AI products > managed ops AI feeds into > certifications/courses (weakest).
Note recency — current vs dated (>3 years old).
**Verdict:** One line. Can this person found or lead an AI services company?
Be direct. If weak, say why. If strong, say what makes them credible and the key risk.
Function must be exactly one of:
Engineering | Sales/GTM | Operations/Delivery | Marketing/Communications | Consulting/Strategy | Product | Finance
Calibration:
- Strong (builder): Devashish Tripathi — agentic AP workflows at Genpact, $1M+ revenue, $1.3B duplicate payments prevented. Delivery-first with quantified outcomes.
- Medium (operational): Marshalin Das — managed 300-person Trust & Safety ops at Wipro. AI fed into workflows but he didn't design/deploy models.
- Weak (GTM only): Sameer Krishnamurthy — sold RPA/agentic AI at WNS-Vuram and Genpact. AI courses, posts about AI. Commercial fluency only, no building.
- Aspirational: Gang Ying Lee — "AI Exploration" in headline, actual work is semiconductor validation and Python scripting. No LLMs or AI-native workflows.
- Adjacent by proximity: Annesha Dutta — managed AI executive community at TheMathCompany. Content/comms role only.
After the card, output ONLY this JSON block — no text after it:
<json>
{
  "name": "Full Name",
  "total_experience": "~X years",
  "function": "Engineering",
  "companies": "Company A → Company B → Company C",
  "most_recent_stint": "Company Name (Mon YYYY – Present, ~X yrs Y mos)",
  "role": "Job Title — one sentence description",
  "ai_exposure": "2-3 sentence honest assessment",
  "verdict": "One direct line on founder/key-hire viability"
}
</json>
"""


def call_claude(linkedin_url: str, about_text: str, exp_text: str) -> dict:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    user_msg = (
        f"LinkedIn URL: {linkedin_url or 'Unknown'}\n"
        f"=== ABOUT SECTION ===\n{about_text}\n\n"
        f"=== EXPERIENCE PAGE ===\n{exp_text}"
    )
    response = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    )
    raw = response.content[0].text

    # Parse <json>...</json> block
    m = re.search(r"<json>(.*?)</json>", raw, re.DOTALL)
    if not m:
        raise ValueError("No <json>...</json> block found in Claude response")
    data = json.loads(m.group(1).strip())
    return data


# ── main pipeline ─────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="LinkedIn Profile Pipeline")
    parser.add_argument("profiles_folder", help="Path to profiles folder")
    args = parser.parse_args()

    profiles_dir = args.profiles_folder
    if not os.path.isdir(profiles_dir):
        sys.exit(f"Error: '{profiles_dir}' is not a directory")

    if not ANTHROPIC_API_KEY:
        sys.exit("Error: ANTHROPIC_API_KEY is not set")

    # Resolve Airtable table ID and ensure required fields exist
    print("Checking Airtable schema…")
    try:
        table_id, existing_fields = get_table_id()
        ensure_fields(table_id, existing_fields)
        print(f"Table ready: {AIRTABLE_TABLE} ({table_id})\n")
    except Exception as e:
        sys.exit(f"Airtable setup failed: {e}")

    # Collect person folders
    person_dirs = sorted([
        d for d in os.listdir(profiles_dir)
        if os.path.isdir(os.path.join(profiles_dir, d))
    ])
    total = len(person_dirs)

    for idx, person_name in enumerate(person_dirs, 1):
        person_dir = os.path.join(profiles_dir, person_name)
        label = person_name.replace("_", " ")
        print(f"[{idx}/{total}] {label} → summarising…", end="", flush=True)

        try:
            about_path, exp_path = find_html_files(person_dir)
            if about_path is None:
                raise FileNotFoundError("No HTML files found")

            with open(about_path, encoding="utf-8", errors="replace") as f:
                about_html = f.read()
            exp_html = ""
            if exp_path:
                with open(exp_path, encoding="utf-8", errors="replace") as f:
                    exp_html = f.read()

            linkedin_url = extract_linkedin_url(about_html)
            if not linkedin_url and exp_path:
                linkedin_url = extract_linkedin_url(exp_html)
            # Last-resort: derive from folder name
            if not linkedin_url:
                # e.g. John_Doe_johndoe123 → try last segment as slug
                parts = person_name.rsplit("_", 1)
                if len(parts) == 2:
                    linkedin_url = f"https://www.linkedin.com/in/{parts[-1]}"

            about_text = extract_text(about_html, 4000)
            exp_text   = extract_text(exp_html, 10000) if exp_html else ""

            data = call_claude(linkedin_url, about_text, exp_text)

            print(" → saving…", end="", flush=True)

            record = {
                "Name":                data.get("name", label),
                "LinkedIn URL":        linkedin_url or None,
                "Total Experience":    data.get("total_experience"),
                "Function":            data.get("function"),
                "Companies":           data.get("companies"),
                "Most Recent Stint":   data.get("most_recent_stint"),
                "Role":                data.get("role"),
                "AI Exposure":         data.get("ai_exposure"),
                "Verdict":             data.get("verdict"),
            }
            save_to_airtable(table_id, record)
            print(" → done")

        except Exception as e:
            print(f" → ERROR: {e}")

        if idx < total:
            time.sleep(DELAY_SECONDS)

    print(f"\nFinished processing {total} profiles.")


if __name__ == "__main__":
    main()
