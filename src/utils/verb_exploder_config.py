"""Verb-exploder structure (tenses, emojis, tags) and shared language settings,
read from YAML so the GUI, the verb-exploder skill and the Anki server's chat
tools all follow the same files:

  prompts/verb_exploder/base.yaml + <language>.yaml  -> persons, negation_emoji, tenses
  config/languages.yaml                               -> decks, vocab note types, ...
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
ALL_POLARITIES = ["affirmative", "negative"]


def _read(path):
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


CORE_SET = "core"


def _merged(language):
    d = ROOT / "prompts" / "verb_exploder"
    return {**_read(d / "base.yaml"), **_read(d / f"{language.lower()}.yaml")}


def verb_exploder_spec(language):
    """{'persons': {label: short}, 'negation_emoji': str, 'question_emoji': str,
    'tenses': [...]} — tenses normalized to {name, emoji, persons, polarities,
    set}; [] if the language defines none. A tense name can appear more than
    once (e.g. its question rows live in another set)."""
    merged = _merged(language)
    persons = merged.get("persons") or {}
    tenses = [
        {
            "name": t["name"],
            "emoji": t.get("emoji", ""),
            "persons": t.get("persons") or list(persons.values()),
            "polarities": t.get("polarities") or ALL_POLARITIES,
            "set": t.get("set", CORE_SET),
        }
        for t in merged.get("tenses") or []
    ]
    return {
        "persons": persons,
        "negation_emoji": merged.get("negation_emoji", ""),
        "question_emoji": merged.get("question_emoji", ""),
        "tenses": tenses,
    }


def has_tenses(language):
    return bool(verb_exploder_spec(language)["tenses"])


def tense_sets(language):
    """Names of the tense sets this language defines, core first."""
    sets = [CORE_SET]
    for t in verb_exploder_spec(language)["tenses"]:
        if t["set"] not in sets:
            sets.append(t["set"])
    return sets


def prompt_overrides(language, tense_set=CORE_SET):
    """Template vars that swap the core grid's prose for another set's:
    `tense_list_<set>` / `conjugation_extra_<set>` in the language's YAML."""
    if tense_set == CORE_SET:
        return {}
    merged = _merged(language)
    out = {}
    for key in ("tense_list", "conjugation_extra"):
        value = merged.get(f"{key}_{tense_set}")
        if value is None:
            raise ValueError(f"{language}: no {key}_{tense_set} in prompts/verb_exploder")
        out[key] = value
    return out


def _tense(spec, conj_lower):
    # longest name first: 'real conditional' must not be read as 'conditional'
    for t in sorted(spec["tenses"], key=lambda t: -len(t["name"])):
        if t["name"] in conj_lower:
            return t
    return None


def _polarity(conj_lower):
    for pol in ("negative", "question", "affirmative"):
        if pol in conj_lower:
            return pol
    return None


def parse_conjugation(conjugation, language):
    """Label -> (tense name, person short, polarity); any part may be None."""
    spec = verb_exploder_spec(language)
    conj_lower = conjugation.lower()
    tense = _tense(spec, conj_lower)
    person = next((short for label, short in spec["persons"].items() if label in conj_lower), None)
    return (tense["name"] if tense else None), person, _polarity(conj_lower)


def expected_grid(language, tense_set=CORE_SET):
    """Every (tense, person, polarity) slot of one tense set."""
    return [
        (t["name"], p, pol)
        for t in verb_exploder_spec(language)["tenses"] if t["set"] == tense_set
        for pol in t["polarities"] for p in t["persons"]
    ]


def add_tense_emojis(sentence, conjugation, language):
    """Wrap a sentence with tense and polarity emojis based on its conjugation label."""
    spec = verb_exploder_spec(language)
    conj_lower = conjugation.lower()
    tense = _tense(spec, conj_lower)
    if not tense or not tense["emoji"]:
        return sentence
    emoji = tense["emoji"]
    inner = {"negative": spec["negation_emoji"], "question": spec["question_emoji"]}.get(
        _polarity(conj_lower), "")
    if inner:
        return f"{emoji}{inner} {sentence} {inner}{emoji}"
    return f"{emoji} {sentence} {emoji}"


def conjugation_to_tags(conjugation, language):
    """Parse a conjugation label into Anki nested tags (tense::, person::, polarity::)."""
    tense, person, polarity = parse_conjugation(conjugation, language)
    tags = []
    if tense:
        tags.append(f"tense::{tense.replace(' ', '-')}")
    if person:
        tags.append(f"person::{person}")
    if polarity:
        tags.append(f"polarity::{polarity}")
    return tags


def language_settings(language):
    """This language's block of config/languages.yaml, or None."""
    return (_read(ROOT / "config" / "languages.yaml").get("languages") or {}).get(language)
