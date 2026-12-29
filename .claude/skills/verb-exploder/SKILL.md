---
name: verb-exploder
description: Generate the full conjugation grid (127 sentences for Turkish: the 88-row core set plus the 39-row extension set) of a target verb via the verb-exploder pipeline, with ElevenLabs audio, and push to Anki using the 'Spoonfed Verb Exploder' cloze model. CLI equivalent of the GUI verb-exploder frame. Use when the user wants to drill all conjugations of a specific verb.
allowed-tools: Bash Read
argument-hint: <verb> [--language Turkish] [--model sonnet]
---

## What this skill does

Replicates the verb-exploder GUI flow (`src/verb_exploder_frame.py`) without the GUI:

1. Loads `prompts/verb_exploder/base.yaml` + the language override
2. Calls Claude CLI with the verb to generate the full conjugation grid (88 sentences for Turkish)
3. Adds tense/polarity emojis to each sentence (Turkish only)
4. Generates ElevenLabs audio (slowed 0.75x)
5. Pushes cards to Anki via AnkiConnect into the language's `learned_deck` (looked up from `database.db`), using the `Spoonfed Verb Exploder` cloze model. Each card is tagged with `tense::*`, `person::*`, and `polarity::*` derived from the conjugation label.

## How to run

Anki must be running with AnkiConnect on `localhost:8765`. The script is permanent and lives in this skill directory — just invoke it with the verb. For Turkish, run **both tense sets by default**, one after the other, without asking:

```bash
python .claude/skills/verb-exploder/run.py <verb>
python .claude/skills/verb-exploder/run.py <verb> --set extension
```

Run only one set if the user asks for just that one, or if the verb already has the other. Other languages have no extension set.

For non-default options:

```bash
python .claude/skills/verb-exploder/run.py gelmek --language Turkish --model sonnet
```

The script accepts:
- positional `verb` (required) — the infinitive, e.g. `gelmek`, `yapmak`, `okumak`
- `--language` (default `Turkish`)
- `--model` (default `sonnet`; pass `opus` for higher quality / slower, `haiku` for cheaper / lower quality)
- `--profile` (default `Alex`) — Anki profile name, used by the audio function
- `--no-vocab` — skip the known-vocab injection (default behavior is to sample ~150 known words from the learned deck and prefer them in generated sentences, mirroring the GUI's checkbox)

- `--set` (default `core`) — which tense set of `prompts/verb_exploder/<language>.yaml` to generate. `core` is the main 88-row grid. Turkish also has `extension` (39 rows: real conditional `-(I)rsA` 🔗, past continuous `-(I)yordu` 🎞️, and `mI` questions — base tense emoji + ❓, tag `polarity::question`). The script generates one set per call, so a full Turkish run is two calls.
- `--csv-out FILE` — generate and structure-check the sentences, write them to FILE and stop (no audio, nothing added). Proofread/edit the file, then:
- `--csv-in FILE` — skip generation and make cards from FILE.
- `--skip-existing` — skip rows whose verb + tense + person + polarity already has a note (safe re-runs / backfills).
- `--suspend` — suspend the new cards after adding them (staging a new tense).

Backfilling the extension set for a verb that already has its core grid:

```bash
python .claude/skills/verb-exploder/run.py gelmek --model opus --set extension --csv-out /tmp/gelmek.csv
# proofread /tmp/gelmek.csv, then
python .claude/skills/verb-exploder/run.py gelmek --model opus --set extension --csv-in /tmp/gelmek.csv --skip-existing --suspend
```

The run now refuses to generate audio if the CSV has a malformed cloze or does not match the set's grid (missing / duplicate / foreign rows). The `verb::` tag reuses the spelling already in the collection (e.g. `verb::Başlamak`).

Expected runtime: ~2-4 minutes total (Claude generation ~1-2 min, then ElevenLabs audio for 84 sentences ~1-2 min).

## After the run

Always suspend most of the new Turkish cards, without asking. Do this once, after both sets are in. A run creates the whole grid, but only about 9 or 10 cards stay active: **one person per verb, harder tenses only**.

1. **Pick the person.** It rotates from verb to verb: 1sg → 2sg → 3sg → 1pl → 2pl → 3pl → 1sg. Find the most recent earlier run (`tag:verb-exploder -is:suspended added:60`, newest note IDs), see which person its active cards share, and take the next one.
2. **Keep active, for that person only:**
   - core: aorist (affirmative + negative), past narrative, necessitative, ability (affirmative + negative), conditional, and the affirmative imperative (optative for 1sg / 1pl; the 3sg imperative for 3pl)
   - extension: the aorist question and the ability question (for 3pl use the 3sg aorist question). If the grid has no such form for the person, keep nothing in its place.
3. **Suspend everything else from the run**: all of present continuous, past definite and future (the easy tenses), all of real conditional and past continuous, and every other person.
4. Check that kept + suspended equals the number of cards created, then tell the user which person was kept.

Only touch cards from this run (`tag:verb::<lemma>`), and never re-suspend cards of a verb the user has already been studying. With AnkiConnect: `findCards` for the cards to keep, `findCards` with that query negated for the rest, then `suspend`.

Do not follow a run with `/suspend-advanced-tenses`: it suspends necessitative and past-narrative cards across the whole collection, including the ones kept here.

## Failure modes

- **`Anki model 'Spoonfed Verb Exploder' not found`**: the cloze model hasn't been created yet. Open the Spoonfed GUI once and trigger verb-exploder so the model is registered, then re-run.
- **`Connection refused on 8765`**: Anki isn't running, or the profile picker is still showing. AnkiConnect only binds the port after a profile is loaded.
- **No `language_configurations` row**: the requested `--language` isn't configured in `database.db`. Use `Turkish` (the default) or add a configuration first via the GUI.
- **Vocab injection**: enabled by default — the script pulls the same card-type/field configuration the GUI uses from `database.db`, fetches notes from Anki, strips HTML/cloze and non-language characters, tokenizes, and samples ~150 known words to inject into the prompt as a soft preference (same logic as `src/decks_homepage.py::load_vocab_from_deck`). Pass `--no-vocab` to disable.

## Notes

- This skill writes no temporary files. The script is permanent; no cleanup needed.
- Output is non-deterministic across runs (the LLM varies sentences each call), so re-running on the same verb produces new cards rather than duplicates of existing ones.
