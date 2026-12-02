"""Verb-exploder skill: generate a full conjugation grid for one verb and push to Anki.

Replicates the GUI flow in src/verb_exploder_frame.py without the GUI:
  1. Load the verb-exploder prompt (base + language override) for the given verb
  2. Generate sentences via the Claude CLI
  3. Add tense/polarity emojis (Turkish only)
  4. Generate ElevenLabs audio (slowed to 0.75x)
  5. Push cards to Anki using the 'Spoonfed Verb Exploder' cloze model with
     conjugation-derived tags (tense::*, person::*, polarity::*)

Usage:
  python .claude/skills/verb-exploder/run.py <verb> [--language Turkish] [--model sonnet]
"""
import argparse, csv, io, json, os, re, subprocess, sys, urllib.request
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

PROJECT_ROOT = Path.cwd()
load_dotenv(PROJECT_ROOT / ".env")
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from utils.prompt_loader import load_prompt
from utils.audio_generating_functions import generate_audio
from utils.anki_connect_functions import strip_html_and_cloze, remove_non_language_tokens
# tense emojis / tags: prompts/verb_exploder/<language>.yaml; decks: config/languages.yaml
from utils.verb_exploder_config import (
    CORE_SET, add_tense_emojis, conjugation_to_tags, expected_grid, has_tenses,
    language_settings, parse_conjugation, prompt_overrides, tense_sets,
)

VOCAB_SAMPLE_SIZE = 150


# ── AnkiConnect ─────────────────────────────────────────────────────
def anki(action, **params):
    payload = json.dumps({"action": action, "params": params, "version": 6}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8765", payload)))
    if r.get("error"):
        raise Exception(r["error"])
    return r["result"]


def get_learned_deck(language):
    """Learned deck for this language: config/languages.yaml, else the GUI's database.db."""
    shared = language_settings(language)
    if shared and shared.get("learned_deck"):
        return shared["learned_deck"]
    import sqlite3
    conn = sqlite3.connect(PROJECT_ROOT / "database.db")
    try:
        row = conn.execute(
            "SELECT learned_deck FROM language_configurations WHERE configuration_language = ?",
            (language,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        raise SystemExit(f"No language_configurations row for {language!r} in database.db")
    return row[0]


def _db_vocab_fields(language):
    """(card type, field) pairs from the GUI's database.db."""
    import sqlite3
    conn = sqlite3.connect(PROJECT_ROOT / "database.db")
    try:
        return conn.execute(
            """
            SELECT ct.card_type_name, cf.field_name
            FROM language_configurations lc
            JOIN card_types ct ON ct.configuration_id = lc.id
            JOIN card_fields cf ON cf.card_type_id = ct.card_type_id
            WHERE lc.configuration_language = ?
            """,
            (language,),
        ).fetchall()
    finally:
        conn.close()


def load_learned_vocab(language, deck, sample_size=VOCAB_SAMPLE_SIZE):
    """Pull learned vocab from Anki — mirrors decks_homepage.load_vocab_from_deck.

    Reads the configured card-types/fields for this language from
    config/languages.yaml (falling back to the GUI's database.db),
    fetches matching notes from the Anki deck, strips HTML/cloze/non-language
    characters, tokenizes on whitespace, dedupes, and returns up to
    `sample_size` random tokens. Returns [] (silently) on any failure.
    """
    try:
        shared = language_settings(language) or {}
        rows = [(ct, f) for ct, fs in (shared.get("vocab_fields") or {}).items() for f in fs]
        if not rows:
            rows = _db_vocab_fields(language)

        types_fields = {}
        for ct, fn in rows:
            types_fields.setdefault(ct, set()).add(fn)
        # The GUI auto-appends this card type; mirror that so verb-exploder
        # cards already in the deck contribute their text to the vocab pool.
        types_fields.setdefault("Spoonfed Verb Exploder", set()).add("Text")

        all_tokens = []
        for card_type, raw_fields in types_fields.items():
            fields = [f.strip() for rf in raw_fields for f in rf.split(",")]
            note_ids = anki("findNotes", query=f'"deck:{deck}" "note:{card_type}"')
            if not note_ids:
                continue
            for info in anki("notesInfo", notes=note_ids):
                for f in fields:
                    cell = info["fields"].get(f)
                    if not cell:
                        continue
                    txt = strip_html_and_cloze(str(cell["value"]))
                    txt = remove_non_language_tokens(txt, language)
                    all_tokens.extend(t for t in txt.split() if t)

        unique = pd.Series(all_tokens).drop_duplicates()
        if len(unique) > sample_size:
            unique = unique.sample(n=sample_size, replace=False)
        return unique.tolist()
    except Exception as e:
        print(f"  (vocab injection skipped: {e})")
        return []


def existing_verb_tag(verb):
    """The verb:: tag as already spelled in the collection (some are
    capitalized, e.g. verb::Başlamak), else the default spelling."""
    default = f"verb::{verb.strip().replace(' ', '_')}"
    try:
        return next((t for t in anki("getTags") if t.lower() == default.lower()), default)
    except Exception:
        return default


def slot_tags(slot):
    tense, person, polarity = slot
    return [f"tense::{tense.replace(' ', '-')}", f"person::{person}", f"polarity::{polarity}"]


def check_rows(df, language, tense_set):
    """Structural problems that must be fixed before any audio is paid for:
    cloze/span shape and, for structured languages, grid coverage."""
    problems, slots = [], []
    for i, row in df.iterrows():
        sentence = row["sentence"]
        if not re.search(r'<span class="target_verb">\{\{c1::[^:{}]+::…[^:{}]+…\}\}</span>', sentence):
            problems.append(f"row {i + 1}: cloze must be <span class=\"target_verb\">{{{{c1::form::…infinitive…}}}}</span>: {sentence[:80]}")
        if not str(row["translation"]).strip():
            problems.append(f"row {i + 1}: empty translation")
        if has_tenses(language):
            slot = parse_conjugation(row["conjugation"], language)
            if None in slot:
                problems.append(f"row {i + 1}: unreadable conjugation label {row['conjugation']!r}")
            else:
                slots.append(slot)
    if has_tenses(language):
        expected = expected_grid(language, tense_set)
        fmt = ", ".join
        problems += [f"missing: {fmt(s)}" for s in expected if s not in slots]
        problems += [f"not in the {tense_set} grid: {fmt(s)}" for s in sorted(set(slots)) if s not in expected]
        problems += [f"duplicate: {fmt(s)}" for s in sorted(set(slots)) if slots.count(s) > 1]
    return problems


# ── Pipeline ────────────────────────────────────────────────────────
def generate_sentences(args, deck):
    # 1. Vocab injection (optional) + prompt
    vocab_instruction = ""
    if not args.no_vocab:
        print(f"Loading known vocab from '{deck}' (sample of {VOCAB_SAMPLE_SIZE})...")
        tokens = load_learned_vocab(args.language, deck)
        if tokens:
            print(f"  injecting {len(tokens)} known words into the prompt")
            vocab_instruction = (
                "The student already knows the following vocabulary words:\n"
                f"{', '.join(tokens)}\n\n"
                "When constructing sentences, prefer using words from this list for "
                "non-verb vocabulary (subjects, objects, adverbs, etc.). This is a "
                "soft preference — if a word outside this list makes the sentence "
                "more natural, that is acceptable."
            )

    prompt = load_prompt(
        "verb_exploder", args.language,
        language=args.language, verb_input=args.verb, vocab_instruction=vocab_instruction,
        **prompt_overrides(args.language, args.tense_set),
    )

    # 2. Claude CLI
    print(f"Calling Claude CLI ({args.model})... ~1-2 min for the full conjugation grid.")
    result = subprocess.run(
        ["claude", "-p", "--model", args.model, "--output-format", "json"],
        input=prompt, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"Claude CLI error: {result.stderr}")

    text = json.loads(result.stdout)["result"].strip()
    text = re.sub(r'^```(?:csv)?\n', '', text)
    text = re.sub(r'\n```$', '', text)

    # Tolerant CSV parse: the conjugation field naturally contains commas
    # ("present continuous, 1st person singular, affirmative") and the LLM
    # sometimes forgets to quote it. Collapse extras back into the last column.
    return rows_to_df(text)


def rows_to_df(text):
    data = list(csv.reader(io.StringIO(text)))
    if not data:
        raise SystemExit("Claude returned no rows.")
    header = data[0]
    ncols = len(header)
    rows = []
    for r in data[1:]:
        if len(r) > ncols:
            r = r[: ncols - 1] + [", ".join(r[ncols - 1:])]
        elif len(r) < ncols:
            continue
        rows.append(r)
    df = pd.DataFrame(rows, columns=header)
    print(f"Parsed {len(df)} sentences.")
    return df



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("verb", help="Infinitive of the target verb (e.g. gelmek)")
    ap.add_argument("--language", default="Turkish")
    ap.add_argument("--model", default="sonnet", help="Claude CLI model (sonnet/opus/haiku)")
    ap.add_argument("--profile", default="Alex", help="Anki profile name (used by audio fn)")
    ap.add_argument("--no-vocab", action="store_true", help="Skip known-vocab injection into the prompt")
    ap.add_argument("--set", dest="tense_set", default=CORE_SET,
                    help="Which tense set of prompts/verb_exploder/<language>.yaml to generate "
                         "(default: core, the main grid; Turkish also has 'extension')")
    ap.add_argument("--csv-out", help="Generate and check the sentences, write them to this CSV "
                                      "and stop (no audio, nothing added) — for proofreading")
    ap.add_argument("--csv-in", help="Skip generation; make cards from this (proofread) CSV")
    ap.add_argument("--skip-existing", action="store_true",
                    help="Skip rows whose verb+tense+person+polarity already has a note")
    ap.add_argument("--suspend", action="store_true", help="Suspend the new cards after adding them")
    args = ap.parse_args()
    if args.tense_set not in tense_sets(args.language):
        raise SystemExit(f"{args.language} has no tense set {args.tense_set!r}; "
                         f"available: {', '.join(tense_sets(args.language))}")

    anki_model = "Spoonfed Verb Exploder"
    audio_source = "ElevenLabs"
    deck = get_learned_deck(args.language)

    if anki_model not in anki("modelNames"):
        raise SystemExit(
            f"Anki model '{anki_model}' not found. Open the Spoonfed GUI's verb-exploder "
            f"once to auto-create it, then re-run."
        )

    print(f"Verb-exploder: verb={args.verb!r} language={args.language!r} deck={deck!r} model={args.model}")

    if args.csv_in:
        df = rows_to_df(Path(args.csv_in).read_text(encoding="utf-8"))
    else:
        df = generate_sentences(args, deck)

    problems = check_rows(df, args.language, args.tense_set)
    if args.csv_out:
        df.to_csv(args.csv_out, index=False)
        print(f"Wrote {len(df)} rows to {args.csv_out}")
    if problems:
        print(f"{len(problems)} problem(s):")
        for pr in problems:
            print(f"  - {pr}")
        if not args.csv_out:
            raise SystemExit("Fix the rows (use --csv-out / --csv-in) before audio is generated.")
    if args.csv_out:
        return

    verb_tag = existing_verb_tag(args.verb)
    if args.skip_existing and has_tenses(args.language):
        def exists(conj):
            q = " ".join(f'"tag:{t}"' for t in ["verb-exploder", verb_tag] + slot_tags(parse_conjugation(conj, args.language)))
            return bool(anki("findNotes", query=q))
        dup = df["conjugation"].apply(exists)
        if dup.any():
            print(f"Skipping {int(dup.sum())} row(s) whose slot already has a note.")
            df = df[~dup].reset_index(drop=True)
        if df.empty:
            print("Nothing to add.")
            return

    # 3. Tense emojis (languages with structured `tenses:` — matches GUI behavior)
    structured = has_tenses(args.language)
    if structured:
        df['sentence'] = df.apply(
            lambda row: add_tense_emojis(row['sentence'], row['conjugation'], args.language), axis=1
        )

    # 4. Audio
    print(f"Generating ElevenLabs audio for {len(df)} sentences...")
    df = generate_audio(df, args.language, args.profile, audio_source)

    # 5. Push to Anki
    print(f"Pushing to '{deck}' / '{anki_model}'...")
    success, errors, new_ids = 0, [], []
    for _, row in df.iterrows():
        extra = conjugation_to_tags(row['conjugation'], args.language) if structured else []
        # verb_tag records the verb lemma so the i+1 feature can treat it as a 'known verb'.
        tags = ["spoonfed", args.model, audio_source, "verb-exploder"] + extra + [verb_tag]
        note = {
            "deckName": deck,
            "modelName": anki_model,
            "fields": {
                "Text": row['sentence'],
                "Translation": row['translation'],
                "Audio": row.get('audio', ''),
            },
            "tags": tags,
        }
        try:
            new_ids.append(anki("addNote", note=note))
            success += 1
        except Exception as e:
            errors.append((row['conjugation'], str(e)))

    print(f"\nCreated {success}/{len(df)} cards.")
    if args.suspend and new_ids:
        cards = anki("findCards", query="nid:" + ",".join(str(i) for i in new_ids))
        anki("suspend", cards=cards)
        print(f"Suspended {len(cards)} new card(s).")
    if errors:
        print(f"Errors ({len(errors)}):")
        for c, e in errors[:10]:
            print(f"  - {c}: {e}")


if __name__ == "__main__":
    main()
