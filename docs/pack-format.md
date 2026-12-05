# Pack format (`pack.yaml`)

A pack is one folder with `pack.yaml` and (optionally) images. The engine validates it on start
(`python bot.py --pack <folder>`) and refuses to run with a message that names the broken key.
Start from `packs/template/pack.yaml`: every key is commented there.

| Section | Purpose |
|---|---|
| `meta` | `id`, `title`, `language`, `description`. |
| `persona` | `speaker_label` (shown before the model's comments), `system_prompt`, `fewshot` (list of `{user, assistant}` voice examples). |
| `prompts` | Templates. `comment`: `{context} {choice} {instruction} {reminder} {hero}`. `bridge`: `{choice} {premise} {hero}`. `verdict`: `{steps} {hero}`. `reminder`: appended to every request (it may address the player by the hero's name). |
| `ui` | Every string the engine can show the player (so the whole bot stays in the persona's voice). `next_phrases` are shuffled labels for the "continue" button. |
| `locations` | Ordered list. Each: `id`, `title`, `body`, `question`, 2-5 `options`, `custom_label`, `custom_prompt`, `context`, `instruction`, `fallback`, optional `image` (a FILE NAME next to `pack.yaml`) and `image_prompt` (a text prompt for an image generator, not used by the bot); every location except the last needs `bridge_premise`. |
| `facts` | Verified trivia: `{triggers: [...], text}`. The **code** attaches a fact when a trigger occurs in the player's choice, so the model never has to recall trivia (see `ui.fact_footnote`). |
| `easter_eggs` | `{triggers: [...] and/or patterns: [regex], reply}`. They cost no move and work anywhere. |
| `hints` | Optional `/hint` texts (only while the story runs, from subtle to direct). |
| `secret_ending` | Optional. `location`, `patterns` (regex), `early_reply`, `late_reply`, `image`, `text`, `final_prefix`. |
| `final` | `text`, optional `image`, `verdict: {enabled, format}` (LLM verdict that refers to the player's real choices). |
| `free_chat` | `prompt`: appended to free-chat requests after the final. |
| `validation` | `required_substring` (every scripted reply must contain it), `forbidden_patterns` (regex; replies matching them are regenerated), `reject_cjk`, `max_chars`. |

## Generated packs (`/create`) and switching quests (`/play`)

`/create` (owner only by default) builds a pack with the local model and saves it to `packs/generated/<slug>/pack.yaml`.
The model writes only story content; the engine strings (`ui`), prompt templates and validation settings are ready-made per language,
and the result is checked with the same `Pack` class that loads hand-written packs. The default "careful" pipeline thinks first:
design brief -> story frame (premise, cast, outline) -> for every scene a plan, then the scene as schema-constrained JSON ->
a critical review of the whole quest -> rewrite of the flagged scenes. A generated pack is a normal pack: open it, edit it,
add `image:` files (`image_prompt` holds a prompt for an image generator). Details: `src/lorequest/core/generator.py`.

`/play` lists every pack under `packs/` (including `packs/generated/`) and is restricted to `owner_id`, regardless of the `create` policy.
The selection changes the owner's active runtime; other users keep the configured default pack. Runtime state and LLM instances remain isolated per user,
but per-user pack switching is not exposed and is a separate planned feature. The owner model preference is restored after a restart.

## How a turn works

1. The player picks option `1..N` or the last number for a free-text move.
2. The engine builds the `comment` prompt from the location's `context`/`instruction` and the **displayed** option text
   (options are rendered from the same list, so screen and model can never disagree).
3. `LLM.ask` generates, cleans the reply (emoji, markdown, length) and validates it (`validation`). Up to three attempts with lower
   temperature, then the location's `fallback` text is used. Nothing broken ever reaches the player.
4. For a free-text move the `bridge` prompt explains how the action leads to the next scene (`bridge_premise`).
5. A verified `fact` is appended by the code if a trigger matches.
6. The player presses a "continue" button, the next location (or the final) is sent.

## Tips for small local models

- Give 2-3 `fewshot` examples; they steer style better than any description.
- Keep prompts short, state the length limit, and list the names the model may use.
- Make the rule you care about checkable in `validation` instead of hoping the model obeys.
- Test with `python tools/eval_models.py --pack <folder> modelA modelB` and read the answers blind.
