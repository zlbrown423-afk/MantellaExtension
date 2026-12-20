# Living World

New code for the persistent NPC simulation. It lives outside `src/` so the upstream Mantella code
only needs small patches, each marked with a `LIVINGWORLD PATCH` comment.

## Milestone 0: baseline and test harness

| Piece | File | What it does |
| --- | --- | --- |
| Traffic recorder | `harness/recorder.py` | Saves every `/mantella` request and reply, with timings, to a JSONL file when `MANTELLA_RECORD_TRAFFIC` is set. Off by default. |
| Scripted LLM | `harness/scripted_llm.py` | Replaces the LLM with scripted replies and keeps every prompt it receives. No API calls. |
| Stub TTS | `harness/stub_tts.py` | Writes silent WAV files and logs which voice spoke each line. |
| Headless session | `harness/session.py` | Runs real Mantella conversations the way the game does (start, continue, player input, end), offline. Can also replay a recording. |
| Test actors | `harness/actors.py` | Player, Gerdur and Hod payloads shaped like the game's. |
| Load sampler | `baseline/measure_baseline.ps1` | Windows script that logs RAM, CPU, GPU and VRAM use while you play. |
| Latency summary | `baseline/summarize_recording.py` | Player-input-to-first-line times from a recording. |
| Baseline checklist | `baseline/BASELINE.md` | The in-game steps for recording the baseline. |

Run the tests:

```
pytest tests/livingworld -q
```

Tests marked `baseline_behaviour` describe known problems in upstream Mantella (for example, one
prompt holding every NPC's memories in a group conversation). Milestone 1 is expected to change them.

## Milestone 1: persistent NPC memory (in progress)

### PR A: SQLite store, stable identity, raw conversation log

| Piece | File | What it does |
| --- | --- | --- |
| World store | `store/world_store.py` | One SQLite file per Mantella world (`data/livingworld/<world>.sqlite`), WAL mode, schema migrations from `store/migrations/` |
| Schema | `store/migrations/001_initial.sql` | The full Living World schema (identity, conversations, knowledge, memories, timelines, jobs) with its append-only and voice-isolation triggers |
| Identity | `store/identity.py` | One `npc` row per actor, keyed by plugin and full form IDs (never by name); locks each NPC's voice the first time it speaks |
| Conversation log | `store/conversation_log.py` | Stores every spoken line as it is played, with speaker, voice and game time. Rows can't be edited or deleted |
| Mantella hooks | `integration.py` | Called from `GameStateManager`; only records, and any error is logged and ignored so the game never waits on it |

Turn it on with `set MANTELLA_LIVING_WORLD=1` before `python main.py`. It is off by default until Milestone 1 is finished.
Mantella's own summaries keep working as before.

Until the game sends plugin file names (PR D), actors outside Skyrim.esm get a placeholder plugin such as
`load_index:05`, which stays stable as long as your load order does.

### PR B: per-NPC memory extraction and recall

| Piece | File | What it does |
| --- | --- | --- |
| Job queue and worker | `memory/jobs.py` | Ending a conversation only queues a job; a background thread runs it. Failed jobs retry after 5 s, 30 s, 2 min, 10 min, 30 min, then stop as `dead`. Jobs left running by a crash restart on the next launch |
| Extraction | `memory/extraction.py` | One AI call per NPC who took part, from that NPC's point of view, using only the lines they heard. Each fact must name the line it came from and who said it, or it is dropped. Facts become `knowledge` rows (`self`, or `told` with the teller and the teller's own copy linked); impressions become `memory` rows |
| Recall | `memory/recall.py`, `memory/remembering.py` | Adds each NPC's own facts and memories (with "about 7 days ago" timing) to Mantella's prompt, reading only that NPC's rows through the timeline views |

Extraction uses Mantella's summary model if one is set, otherwise the main model. One conversation costs one
extraction call per NPC in it.

### PR C: one NPC per AI call in group talk, voice check

| Piece | File | What it does |
| --- | --- | --- |
| Group turns | `dialogue/group.py` | Each NPC gets their own AI call with their own one-on-one prompt (their bio and their recall only) plus a note naming who else is present. Others' lines are shown as "Name: text". A reply that tries to speak as someone else is cut off there |
| Who speaks | `dialogue/group.py` | The NPC the player names first, otherwise the one who did not speak last. If the speaker names another NPC, that NPC answers next, up to 2 speakers per player turn |
| Voice check | `integration.py` (`voice_allowed`) | Before synthesis, the voice Mantella picked must match the NPC's bound voice, or no audio is made and the error is logged. If the game itself now reports a different voice type for the actor (leveled guards rebuilt after a cell reset), the binding follows the game instead |
| Call log | `integration.py` (`record_dialogue_call`) | One `llm_request` row per dialogue call with the speaker, and a `decision_trace` row listing the knowledge and memory ids that call's prompt held |

Radiant conversations (two NPCs, no player) still use Mantella's own single call for now.

#### Private notes on the player's line (`dialogue/private_notes.py`)

Living World adds notes for the AI to the player's line. A note that belongs to one NPC is a `PrivateNote`
naming that NPC's game ref_id. In group talk `thread_for` shows each speaker only their own private notes
plus every shared note, and `src/remember/summaries.py` writes each NPC's summary from the same filtered
view, so no NPC sees or later remembers another NPC's private note.

| Private (owner only) | Shared (everyone present heard or saw it) |
| --- | --- |
| Place memories when the player names a place (`_topic_notes`), field reports to whoever gave the job (`_spatial_notes`), body language an NPC noticed and how it makes them feel (`body_events`), an intimate scene the NPC is in or can see (`scene_notes`), a woman's heart and desires (`personality_notes`), the superior's guard record: first orders and report outcome (`guard/service.py`) | Misheard-word and lead notes, names learned aloud (fog), identity corrections, party asks/dismissals, arrests, touch consent given or withdrawn, the player's yes / no to undress and trips, side-job instructions |

In group talk a private note with an unknown owner is shown to nobody. One-on-one prompts are unchanged.


**Crowded talks (2026-11-24):** with three or more NPCs present, the first speaker is the NPC who has gone longest
without speaking (never the one who spoke last), instead of the first one listed, so one NPC no longer answers
nearly every turn. Each reply in such a crowd is also asked to stay to one or two short sentences. The TTS no
longer reloads a fallback voice before every line when a character's own voice model is not installed
(`TTSable._needs_voice_change`).

### PR D: save reloads and plugin names (server side, with the Mantella-Spell `living-world-m1` branch)

| Piece | File | What it does |
| --- | --- | --- |
| Timelines | `store/timeline.py`, `store/migrations/002_game_load.sql` | The game sends, with each conversation start, the timeline its save was on, a random number picked at load, and the save's game time. If that timeline has rows from after the save, a new timeline branches at the save's game time, so NPCs forget what came after it. Loading the later save makes its timeline active again. Nothing is deleted |
| Plugin names | `store/identity.py` | Uses `mantella_actor_base_plugin` / `mantella_actor_ref_plugin` from the game when present, instead of the load-order placeholder |

The reply to a conversation start carries `mantella_lw_timeline_id`, which the game keeps in its save.
Without the game-side change nothing new is sent, and everything stays on one timeline.

### World key: renaming the character keeps the memories

Mantella names a world (the `.sqlite` file and its own summary folder) after the player's name plus the
MCM World ID, so a rename, or a new game that runs as "Adventurer" until the name is set, used to start
an empty world. `store/worlds.py` fixes this with a world key kept in the save (`mantella_lw_world_key`,
stored by Mantella-Spell in `MantellaRepository.LivingWorldWorldKey`):

| Request | World used |
| --- | --- |
| Carries a key | That world, whatever the player is called now |
| Key field empty, no save loaded yet (a New Game) | The name-based world, or `<name>-2`, `-3`... if that one already exists, so two new games never share the default "Adventurer1" |
| Key field empty, a save was loaded (saves from before keys, or the MCM World ID was just changed) | The name-based world, as before |
| No key field (older game scripts) | The name-based world, as before |

Every start reply carries the key, and Mantella's summaries use the same world. Diary requests send the
key too. Changing the World ID slider clears the key, so that still starts a separate world.

### Backup before schema migrations

When a world database that already holds data has migrations waiting (a new build added a
`store/migrations/NNN_*.sql` file), `store/migration_backup.py` first copies it with SQLite's online
backup API (so rows still in the `-wal` file are included) into `data/livingworld/backups/` as
`<world>.v<from>-to-v<to>.<UTC time>.sqlite`. The copy must pass `PRAGMA integrity_check`, hold the same
schema version and the same row count in every table as the live file; it is written as `*.partial` and
renamed only then (retrying while OneDrive holds it).

* Backup fails (disk full, check fails, file locked): nothing is migrated, the database is left as it
  was, and `MigrationBackupError` stops that world from opening, with the reason in the log.
* A migration fails: that file is rolled back, the copy is written back over the database (undoing the
  earlier migrations of the same run too) and `MigrationFailed` says where the copy is.
* New (empty) and up-to-date worlds take no copy. The newest 5 copies per world are kept
  (`set MANTELLA_LW_MIGRATION_BACKUP_KEEP=10` to change). Off: `set MANTELLA_LW_MIGRATION_BACKUP=0`
  migrates without a copy.

## Perception prototype: grabs, eating and drinking, witnesses

NPCs remember being grabbed by the player and seeing it happen, and seeing someone eat or drink,
with no LLM call. Game side: the Living World build of Mantella-Spell (`MantellaRepository.psc`).

| Piece | File | What it does |
| --- | --- | --- |
| Records | `perception/records.py` | Parses the text records the game queues under the context key `mantella_lw_events` (format in the module docstring); maps skeleton nodes to body parts and items to food, drink, alcohol or potion |
| Who perceived it | `perception/formation.py` | A nearby NPC "saw" the event only with line of sight and within 20 m; confidence falls from 0.95 at 8 m to 0.5 at 20 m |
| Memories | `perception/formation.py` | One first-person memory per NPC, by role: experienced (the person grabbed), witnessed (a bystander), or did it. Each has an interpretation from local rules (relationship, duration, body part); a witness never learns why |
| Storage | `perception/pipeline.py`, `store/migrations/003_perception.sql` | One `world_event` (objective record), `event_witness` rows, `memory` rows with `source_kind`, `interpretation`, `confidence`, `event_id`; duplicates dropped by the game's event key |
| Reactions | `perception/pipeline.py` | Small trust changes as `relationship_change` rows; `v_relationship` sums them on the active timeline, so a reload undoes them |
| Recall | `memory/recall.py` | Marks each memory "it happened to me" or "I saw it myself", adds what the NPC made of it, and lets the NPC raise a fresh one unprompted |
| Simulation | `harness/perception.py` | Builds records exactly as the game does, for tests without Skyrim |

Not detected yet: touching without grabbing, pushing and bumps (HIGGS and PLANCK do not expose them),
NPCs eating, and environmental events. Records reach the server with the next Mantella request, so a
memory forms when a conversation next starts or continues.

## Clothing awareness and drinking

Both are perception changes. Neither changes a relationship, and drink never changes what an NPC is
willing to do: every prompt that mentions drink says that anything the NPC would refuse sober, such as
undressing or intimacy, they still refuse.

| Piece | File | What it does |
| --- | --- | --- |
| Attire records | `perception/records.py` | Type `attire`: what one person wears in the body slot (`cover` = clothing, armor or none). The game sends one per nearby person with every request (`mantella_lw_attire`) and queues one when the player takes off or puts on body clothing |
| Attire memory | `perception/attire.py` | Stores only changes, as `attire` world events on the active timeline. Someone seen with nothing in the body slot gives each NPC who could see them (line of sight, within 20 m) a memory, and the NPC themself one too. NPCs who arrive later while it lasts get the same event once. Dressing again closes it |
| Drink action | `data/actions/livingworld_drink.json` | "Drink": the NPC drinks ale, mead, wine and the like from their own inventory. Only loaded with `MANTELLA_LIVING_WORLD=1` (actions marked `living_world`) |
| Intoxication | `perception/intoxication.py` | Counts the NPC's own drinks (skooma does not count); about 0.35 drinks wear off per game hour. Stages merry, tipsy, drunk, very drunk change speech, mood and social behaviour: louder, looser lips with gossip and secrets, singing and dancing, affection or quarrels by temperament. Memories formed while drunk are marked hazy and less certain |
| What an NPC notices | `perception/awareness.py` | Adds to each NPC's own prompt: who present has no clothes or armor on (including themself), their own drink stage, how many drinks they saw others present have, and which other adults are nearby but not in the conversation (so they can judge privacy) |
| Chosen undress | `perception/attire.py` | An attire record with `via=action` (the Undress action) is remembered as the NPC's own choice: "I chose to take off my clothes" for them, "I saw Gerdur take off their clothes" for witnesses within sight |

## Actions: sit, stand up, go there, order drinks, undress, dress

Extra actions the LLM can use, offered only with `MANTELLA_LIVING_WORLD=1`. They are ordinary
action files (`actions/*.json`, same format as `data/actions/`), loaded by `FunctionManager.load_all_actions`.
They work in Mantella's basic mode ("Sit: ..." at the start of a reply) and with advanced actions on.
Refusing is not calling the action, so each description tells the NPC it may refuse in character.
Drinking is the `Drink` action above.

| Action | Game side (Mantella-Spell `MantellaRepository.psc`) |
| --- | --- |
| `Sit` (furniture: pointed, seat, chair, bench, stool, bed) | The furniture the player last pointed at in VR (within 20 s), else the nearest free one of that kind in the cell, found by name. The NPC walks there, sits or lies down, and sits back down if their AI makes them get up, for up to 3 minutes |
| `StandUp` | Ends a sit or stay order and gets the NPC out of the furniture |
| `GoThere` | Walks to the last non-person thing the player pointed at and stays near it for up to 3 minutes (a pointed seat means Sit). People: use upstream `MoveTo` |
| `OrderDrinks` (bartender, drink: mead/ale/wine, payer: player/npc) | Walks to the bartender (named, else the person the player last pointed at), buys two of the drink at its base value each, walks back and hands one to the player. The drink is the bartender's own, else the kind of a bottle standing in the cell. If the payer cannot afford it, the NPC comes back empty-handed. Queues a `purchase` perception record: the buyer, the bartender and witnesses remember the round (world event type `trade`, so it never counts as drinking) |

| `Undress` | The NPC's own choice, never an order. The game unequips every worn armor and clothing item (weapons stay, nothing leaves their inventory) and remembers what it took off. If their AI puts something back on, it is taken off again, for up to 10 minutes, until `Dress`, combat or a new undress. Queues an attire record with `via=action` and witnesses. Children are refused in game and ignored by the server |
| `Dress` | Puts back on what `Undress` took off (else the NPC's AI picks their outfit) and queues an attire record with `via=action` |

Undress consent: the description and basic-mode prompt tell the NPC to decide in character from their
personality, relationships and memories, mood, and the situation (privacy, who else is nearby, safety).
Being asked, flattered, given gifts or offered gold is only weighed, never an obligation, and drink never
makes them more willing. Nothing in code makes them agree; refusing is not calling the action.

Undress from words (`dialogue/undress_words.py`): the dialogue model often has the NPC say "I suppose it might
be time to take a dip without my tunic" without calling `Undress`, so nothing happened in game. Now, when the
NPC's own line says she is taking something off now, the game shows "Fralia is taking off her tunic. Let
Fralia? Say yes or no." On yes, her next line carries `Undress` with `item` (`body`, `feet`, `hands`, `head`,
`cloak`, `jewelry` or `all`), so only that piece comes off, unless that line backs out ("actually, I'd rather
not"). On no she keeps it on and the model is told. The yes is the player's, after she already chose it: the
question is never asked before she says it herself. Limits nothing overrides (no question, and the model
hears she thought better of it): children never; drunk or worse, nothing that leaves her bare; and her
personality profile's limits for the main garment ("no intimacy with anyone", "nothing intimate with someone
she does not know well" with familiarity under 0.2, "not where people can see" while other adults are near).
`Dress` puts back what was taken off. Off: `set MANTELLA_LW_UNDRESS_PROMPT=0`.

When there is nothing to sit on or nowhere pointed at, the game adds an in-game event line so the NPC can say so.

**Cavalry orders by voice** (`livingworld/dialogue/cavalry_orders.py`). With the Whiterun Cavalry Training
Grounds mod (WhiterunCavalryTraining.esp 0.7.0 or later) installed, the player can give the riders' orders out
loud during any conversation: "mount up", "dismount", "fall in" (column), "line abreast", "at ease", "rally to
me", "rally at the hall". Questions, "don't…", orders for later ("when we reach the gate, dismount") and
reported speech do nothing. Up to three orders per line, in the order spoken, go to the game with the next NPC
line as `mantella_lw_cavalry_order` (one digit per order: "mount up and fall in" = 13); the model gets a note so
the NPC can answer like a rider. Without the cavalry plugin the game ignores it. Off:
`set MANTELLA_LW_CAVALRY_VOICE=0`.

## Reputation and gossip (S1: word gets around Riverwood)

On with `MANTELLA_LIVING_WORLD=1`. Switch gossip off with `set MANTELLA_LW_GOSSIP=0` (claims and opinions
are still recorded). No AI call is made for any of it except one more field in the existing extraction call.

| Part | Where | What it does |
| --- | --- | --- |
| Seed | `social/data/riverwood.json`, `social/seed.py` | Riverwood's households, kin, friendships and rivalries (Hod and Gerdur married; Sven and Faendal rivals over Camilla), village membership and how gossipy each person is. Matched by Skyrim.esm base form ID, applied once each person has been seen. Edit the JSON freely |
| Claims | `social/claims.py`, table `claim` | Something people can pass on: "Torvar grabbed Gerdur by the left forearm". Made from perceived events (grabs, drinking, buying a round); each person who saw it holds a copy (`knowledge.claim_id`, `believed`) |
| Event processor | `social/processor.py`, table `event_cursor` | Reads `world_event` once per consumer, so each event is appraised once; later goals, player knowledge and body language plug in here |
| Gossip | `social/gossip.py` | When a conversation starts, the village is caught up from its last `sim_tick` in quarter-day steps (at most 60 steps, 150 ms budget). Household and close friends talk most, rivals hardly at all; gossipy people pass news on more; old news fades after 7 days and stops after 30. Each telling is a `gossip_exchange` event, the listener gets their own copy with how much they believe it (trust in the teller, never above 0.9), and their view of the person it is about moves |
| Reports | `memory/extraction.py` | The extraction call also returns "reports": someone telling the NPC what a person did ("I helped Gerdur fix the mill wheel"). Each must cite the line and speaker, like facts; it becomes a claim the NPC can repeat |
| Prompt | `memory/recall.py` | Up to 3 things the NPC was told, with who told them and how sure they are ("I'm not sure I believe it. I did not see it myself."), and a line on how they feel about the player from their own relationship values (`v_relationship`, now with respect, admiration and suspicion) |
| Children | `store/minors.py`, `npc.is_child` | Child NPCs are left out of everything Living World works out: no grabs, clothing, drinking, witnesses, memories, seed, gossip or reputation. Recognised by Mantella's character list (child voices), a child race or voice type, and on the game side by `Actor.IsChild()` |

## Reputation layers and player knowledge (S2)

On with `MANTELLA_LIVING_WORLD=1`. Switch it off with `set MANTELLA_LW_REPUTATION=0` (S1 gossip keeps
working). Hints for the player: `set MANTELLA_LW_INFO_LEVEL=minimal|balanced|informative` (default balanced).
No AI call. Migration `009_reputation.sql`.

| Part | Where | What it does |
| --- | --- | --- |
| New game events | `perception/records.py` (`gift`, `theft`, `hit`), `perception/formation.py` | The player handing an NPC something outside trading, a theft or picked pocket the game itself counted, and the player hitting an NPC who was not an enemy. Each gives the receiver/victim and onlookers a memory and a change of view, and becomes a claim (`gifted`, `stole`, `pickpocketed`, `hit`). A picked pocket goes unnoticed by the victim and is only seen from close by. A theft victim only knows if they saw it |
| Standing by domain | `social/reputation.py`, `standing_change` / `v_standing` | One person's view of another in generosity, honesty, reliability, gentleness, decency, lawfulness and standing (positive = the good end; `trade` is kept for the civic systems). Moved by what they saw (`claims.appraise`) and, less, by what they heard and believed (`claims.hear`), scaled by how much they care about that area (traits) and how close they are to the victim |
| Opinions | `belief` / `v_belief` | Formed when a standing passes 0.2 ("Torvar is generous"; "Torvar is a thief" past 0.5), dropped when it falls back under 0.1. NPC prompts show up to 3 about the player and the people present: "What I've come to think: Torvar is generous (I've seen it myself)." |
| Community and faction views | `v_community_reputation`, `v_faction_reputation`, `community_stance` | Computed when read, never stored: the influence-weighted average of members' own views per domain, plus `regard` from `v_relationship`, and `reach` (the share of the place that has any view). Each guard org in `guard/data/orgs.json` becomes a faction whose members are the guards met in play; guards weigh lawfulness 2.5x and generosity 0.5x. Skyrim's own bounty stays the game's business |
| Retelling | `social/gossip.py` | Each retelling may grow (likelier from dishonest or drunk tellers) or, from honest people, shrink a little (`gossip_exchange` payload `distorted`). A witness who meets someone holding a blown-up version sets it straight (`gossip_correction`): the listener's copy goes back to the true size and the extra they made of it is taken back |
| Traits | `social/traits.py` | Seeded once per person from their Mantella bio by word rules (gossipy, honest, trusting, loyal, bold, greedy, temper, law, family, wealth, honor, modesty, warmth, reserve). A seed file entry always wins. Read: gossipy, honest, trusting, loyal and the values |
| Player hints | `social/hints.py`, `player_notice` | Balanced: at most one hint per conversation start, only about the player or someone they have talked to 3+ times, as hearsay naming who was talking, so the player knows whom to ask ("You overhear Hilde talking about Hod."). Informative: up to 3 with names ("Hod has heard that you helped Gerdur."), plus what the place makes of you in the first conversation after a load. Never about something the player saw; each claim once; shown as notifications with the first NPC line (`mantella_lw_hints`). What the player overhears is stored as their own `knowledge` (`overheard`), which no NPC reads |
| Game side | Mantella-Spell `MantellaRepository.psc` (LIVINGWORLD PATCH: reputation) | Gift (`OnItemRemoved` to an actor, not in barter or container menus, merged per person for 10 s), theft (`OnTrackedStatsEvent` "Items Stolen"/"Pockets Picked" paired with the last `OnItemAdded`), hit ("Assaults" count, or a conversation NPC's `OnHit`; once per person per 15 s) |

## Fading relationships and reputations

On with `MANTELLA_LIVING_WORLD=1`. Switch it off with `set MANTELLA_LW_FADE=0` (takes effect when the server
next opens the world; the views then show the plain sums exactly as before). No AI call, no game-side change.
Migration `026_relationship_fade.sql`, which lists every rate.

Before this, every change to how one person feels about another and to their view of someone's honesty,
decency and so on was summed for ever, so one bad evening (a hundred grabs) set a permanent ceiling. Now each
change counts less as it ages: nothing fades for 3 game days, then the fading part halves after another H days
(fear 7, jealousy 7, suspicion 10, attraction and satisfaction 20, trust, affinity, admiration, intimacy and
commitment 30, respect 45, familiarity 120). A lasting mark stays (10 to 60 % of each change, by feeling), but
the lasting part is held within a cap (0.15 to 0.8), so it is never a ceiling: a kind act later still moves the
NPC. Feelings fade toward the seeded base row, not to zero. People who keep meeting keep adding fresh changes,
and fresh changes never bring old faded ones back.

| Part | Where | What it does |
| --- | --- | --- |
| Feelings | `v_relationship` (faded), `v_relationship_raw` (the plain sums) | Same columns as before, so every reader gets faded values. Kin (`kinship` set), spouses and partners never fade: they meet every day off screen where nothing is recorded |
| Standing | `v_standing` (faded), `v_standing_raw` | Seen first-hand fades over 40 days, only heard over 15; lasting part 40 %, cap 0.4. Opinions (`belief`) drop as before once a faded standing falls back under 0.1 and the opinion is next checked |
| Clock | `fade_clock`, `store/fading.py` | "Now" is the start of the newest conversation on the active timeline or the game time of the save just loaded (triggers), so an older save shows feelings as they were then. No clock yet means no fading |
| Speed | index `relationship_change_pair` | Reading one pair now uses an index instead of scanning every change in the world |
| Children | | Living World keeps no relationship rows for children, so nothing here touches them |

### Who knows what (read-only inspection tool)

Answers "why did Hilde say that?" without reading SQLite by hand. It reads the same views the prompts use
(`v_known_facts`, `v_claim_knowledge`, `v_visible_memory`, `v_belief`, `v_name_known`) on the active save
timeline, and says how each item was learned: seen, told by whom (and how many retellings from the
witness), overheard, worked out, planted by hand, with the line of dialogue it came from.

```
python -m livingworld.social.who_knows --db World.sqlite summary          # counts, who knows most, most-spread claims
python -m livingworld.social.who_knows --db World.sqlite npc Hilde        # everything Hilde knows, and how
python -m livingworld.social.who_knows --db World.sqlite about Hod        # everyone who knows something about Hod
python -m livingworld.social.who_knows --db World.sqlite claim 12         # is it true, and who told whom
python -m livingworld.social.who_knows --db World.sqlite search flirt --npc Hilde
```

Names: exact or part of a name (any case), `#12` for an id, or `player`. Options: `--timeline N` (look at
another save timeline), `--json`, `--limit N`. The world file is opened read-only only long enough to copy
it into memory; every query runs on that copy, so it never writes to the world (a test checks the file's
bytes) and is safe while Mantella runs, though a copy of the database is still the recommended input. The
server never imports it (a test enforces that).

## Romance between NPCs (R1: off screen)

Off unless you set `MANTELLA_LW_ROMANCE=1` (on top of `MANTELLA_LIVING_WORLD=1`). No AI call and no animation:
everything is decided on the server and recorded as having happened off screen (`encounter.mode = 'offscreen'`).

| Part | Where | What it does |
| --- | --- | --- |
| Tables | `store/migrations/005_romance.sql` | `romance_bond_change` + `v_romance_bond` (what a pair agreed: courting, dating, partners, betrothed, married, affair, ended), `place`, `encounter`, `consent_decision`; `v_relationship` gains intimacy, commitment, satisfaction and jealousy. All on the save timeline, so loading an older save rolls romance back |
| Seed | `social/data/riverwood.json` (`romance`, `places`) | Romance traits per person (romantic, drive, monogamy, jealous, flirtatious, shy, modesty, attracted_to, intimacy_boundary) and the places people can be alone. Hod is curious and flirts; Gerdur keeps to him less firmly and his flirting hurts her, so she is the likeliest to stray. Seeded spouses start out married |
| Simulation | `social/romance.py` | Caught up with gossip in quarter-day steps. Attraction drifts toward a fixed per-pair "spark" (most pairs have none); people with strong private interest ask to court, rarely ask for an affair; a no gets a cooldown and two nos end the asking; bonded pairs spend evenings and, at night, private time in the most private free place; taken people may flirt where others see; jealousy and unhappiness can end a bond; exes with closeness left may reconcile. Paced slowly: at most one new courtship or affair a week in a village, one bond change per person every 3 days, one night together per pair per day |
| Consent | `social/consent.py` | Each person's own yes, asked separately at invite, arrival and start, logged with its reasons. Hard limits first (child, the person's own boundary for the bond stage, fear, anger, grief, very low mood, heavily drunk, not private enough), then their own wish against their own threshold. Never reads gifts, gold, debts, rank, the other's wish or the player. Drink never raises a yes. Saying no costs the person who says it nothing |
| Consequences | `social/claims.py`, `romance.on_learned` | Romance events become claims (flirted with, spent the night with, broke up with, married...). Inn staff and housemates may notice; private claims spread mostly between close people. A partner who sees or hears of a flirt or a night elsewhere gets jealous, less satisfied and (for a night) trusts less. Encounters never raise attraction or trust |
| Prompt | `memory/recall.py` | The NPC's own love life in their words ("Hod is my spouse, but I've been jealous lately", "I've been secretly seeing Faendal...") |

Everything is on the save timeline: loading an older save takes back the gossip that happened after it.

## Hygiene (removed 2026-12-04)

The dirt and hygiene system (H1) is gone at the user's request: nobody gets grimy, bloodied or "freshly bathed",
nobody remarks on anyone's cleanliness, NPCs no longer take baths off screen, and the "debug max dirt" /
"debug clean" test commands no longer exist (said aloud they are still hidden as debug lines, and do nothing).
`MANTELLA_LW_HYGIENE` and `MANTELLA_LW_HYGIENE_DEBUG` are no longer read. New personality profiles never
dislike "dirt and stink" (`poor_hygiene`); stored profiles that have it keep it, but it is never shown to the model.

What is left: the game still sends a `fight` record for the player and each adult ally once a fight ends, and
a `swim` record when the player stops swimming. `perception/body_log.py` logs each once (no dirt, no blood) in
the old `hygiene_change` table (migration 006 is kept, so old databases still open; nothing was deleted from
them). Fights still count for guard duty and become shared fight memories; a swim still washes off the mess
after an intimate scene (`intimacy/climax.py`).

What someone with no clothes on looks like depends on the body mods: `set MANTELLA_LW_UNDRESSED_LOOK=`
`underwear` (vanilla bodies), `female_nude` (CBBE / BHUNP; the default) or `nude` (also SOS / TNG). The game
now sends each person's sex on attire records.

Migrations are now applied by version number present, not by "above the highest", so feature branches
(005 romance, 006 hygiene) can merge in either order.

## Whisper echoing the mic hint

Before each player turn Mantella hands Whisper a hint ("This is a conversation with Hulda in The Bannered
Mare.") so names are spelled right. On breath, room noise or a click Whisper often writes that hint back out
as if the player said it, which then showed in the log and `[Mic]` HUD and went to the NPC as the player's
line. `Transcriber._transcribe` now runs Whisper's text through `audio/prompt_echo.py`: a sentence that
starts with the hint's first five words ("this is a conversation with") is dropped, real speech after it is
kept, and an echo with nothing else counts as nothing heard. Logged as `Dropped Whisper echo of the mic hint`.
The hint itself is unchanged and was never part of the NPCs' prompt. Off with `set MANTELLA_LW_PROMPT_ECHO=0`.

## What the mic heard (raw speech recognition HUD)

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_ASR_HUD=0`. How long the line stays
up: `set MANTELLA_LW_ASR_HUD_SECONDS=8` (1-60). Code: `dialogue/asr_hud.py`; needs the Mantella-Spell
`MantellaConversation` build that reads `mantella_lw_asr_*`.

| Part | What it does |
| --- | --- |
| Capture | `Conversation.process_player_input` keeps the text exactly as the speech recognition returned it, the moment it arrives, before misheard-speech notes, leads, guard words or anything else reads it. Typed lines (VR typing window) and the silence auto-response are not speech recognition and are never shown. |
| Reply | `GameStateManager.player_input` adds `mantella_lw_asr_heard` (string[]), `mantella_lw_asr_shows` and `mantella_lw_asr_gap` to whichever reply goes back for that turn (NPC talk, action, or the stale-events re-send), once. Nothing else in the reply changes, and the NPCs get the same line as before. |
| Game | Shown in the notification corner as `[Mic] "..."` (long lines as `[Mic 1/2]`, `[Mic 2/2]`, at most 3), not as a subtitle. A notification fades after a few seconds, so it is shown again every 4 s until the display time is up (8 s = twice). One string array per player turn; no polling. |

This is what entered the system, not what an NPC believes it heard: per-NPC perception (misheard
speech below) only adds notes for the NPCs and never changes this line.

## Fewer "How about you?"

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_TURN_BACK=0`. No extra AI call.
Code: `dialogue/turn_back.py`.

| Part | What it does |
| --- | --- |
| Rule | Each prompt tells the NPCs never to hand questions back ("What about you?", "And you?", "And yourself?"): said flatly it sounds cold. Instead they react, give an opinion, add a detail, ask one warm, specific question, or just stop. |
| Rephrase / trim | `ChatManager.generate_sentence` passes each spoken NPC line through `LivingWorld.trim_turn_back` before TTS. A bare hand-back at the end of a line (with an optional "friend", "traveler" or a name) never reaches the voice as is. The first one from an NPC in a while is reworded into a warmer question ("How have you been keeping?", "How's the road been treating you?"...), and one the same NPC repeats within their next 3 replies, or in the same reply, is cut. Specific questions ("How about you, ever been to Solitude?", "How about you come with me?") are never touched, and a line is never cut to nothing when it is all the NPC has said this reply (it is reworded instead). The changed text is what the voice and the conversation history get. Logged as `handed the question back; '...' -> '...'`. |

## Misheard speech

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_HEARING=0`. No extra AI call.
Code: `dialogue/hearing.py`.

| Part | What it does |
| --- | --- |
| Rule | Each prompt tells the NPCs the player's words can arrive garbled. A line that makes no sense gets an in-character check ("Thane, you say?") or a request to say it again, not a literal answer. A clear line with one wrong word is just answered. |
| Note | Each player line is checked against a list of commonly misheard Skyrim words ("stain of white run" -> "thane of Whiterun", "Kai's" -> "Caius", "yarl" -> "Jarl") and against near misses of the names of the people present ("Gerdar" -> "Gerdur"). Hits are added before the line as a narration note. The player's words are never rewritten. Add words to `MISHEARD`. |

## Trips: "let's go to the farm" actually sets off

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_TRIPS=0`. No extra AI call. It uses Mantella's own `LeadTo` /
`TravelTo`; the arrival and door handling is in Mantella-Spell (see In the game below). Code: `dialogue/trips.py`, place list `dialogue/travel_places.json`
(copied from Mantella-Spell `MantellaLocationUtils.psc`).

| Part | What it does |
| --- | --- |
| Watch | When an NPC line agrees to set off ("let's head to Battle-Born Farm", "follow me", "I'm right behind you") and the reply did not call LeadTo / TravelTo / Follow itself, the place is taken from that line or from what the player asked for in the last few lines. Names are matched loosely ("Brees home" -> Breezehome); the place where the conversation is happening is skipped. |
| Ask | The game shows "Go with Alfhild to Battle-Born Farm? Say yes or no." When the name could be several places, it shows numbered choices ("say one or two"). Nothing moves before the player answers. |
| The farm | "the farm", "home", "the mill" and similar mean the place of that kind named earlier in the conversation ("I run the Battle-Born Farm") or in the NPC's bio. A line with no place at all ("Follow me!") uses the place named in the last few lines. |
| Follow | When the player said "follow me" / "come with me" and the NPC answers "I'm right behind you" with no place in mind, the question is "Have Lydia follow you? Say yes or no." and a yes carries Mantella's `Follow`. |
| Go | "Yes", "lead the way", "I'm following you", "one", "two" or the place's name puts `LeadTo` (the NPC walks, the player follows) on the NPC's next line, with a note so the NPC speaks as if setting off. If LeadTo is in Disabled Actions, `TravelTo` with `leave_now`. "No" drops it for the rest of the conversation; an ignored question lapses after two lines. |
| Stop | "Stop leading me", "cancel the trip", "let's turn back", "change of plans" (or a plain "stop" / "wait here" while an NPC from this conversation is leading) puts Mantella's `CancelTravel` on the NPC's next line. With Mantella-Spell's LeadTo watcher, that now ends a LeadTo too. Needs CancelTravel not to be in Disabled Actions. |
| In the game | Mantella-Spell `MantellaAdvancedAction_LeadTo` watches each lead every second: it ends the trip on arrival ("Alfhild has brought you to Battle-Born Farm."), brings the leader through a load door when the player went through and the leader stayed behind, and drops the trip when the player stops following. Before this the NPC paced in and out of doors at the destination forever. |

## Trade: a deal agreed in conversation actually happens

"I'll give you 100 gold for those two amethysts" used to go nowhere with anyone who is not a merchant:
Mantella's Barter only opens for shopkeepers (Skyrim ignores it on a guard), and Inventory only opens a
window. The `Trade` action (`actions/trade.json`) names what each side hands over; `actions/trade.py`
tidies the AI's wording ("two amethysts", "100 septims") into counts, gold and name spellings, and the
game (Mantella-Spell `LwTrade`) checks the player really has the goods and gold, then swaps everything at
once and tells the NPC "Trade done: ...", or why it did not happen. An NPC short of coin pays the rest
from their savings (added). Barter on a non-merchant now opens their pack instead and says so.

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_TRADE=0`.

## Leads: ask about someone without saying their name

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_LEADS=0`. No extra AI call.
Code: `dialogue/leads.py`, table `player_lead` (migration 011).

| Part | What it does |
| --- | --- |
| Learning | When the player asks after someone ("Do you know where vault is?"), a name in the NPC's answer that sounds like one of the player's words ("Vald? He owes Maven...") becomes a lead, spelled the way the NPC spelled it. Names the misheard list fixes in a question ("named Wald") count too, and so does a name said right that the NPC repeats. Kind (person, place, thing) comes from the name and the words around it. |
| Phrases | "the man/woman/one I'm looking for" (newest person), "the place I'm looking for" (newest place), "what I'm after" / "my lead" (newest of any kind). The line carries a note: `When Torvar says "the man I'm looking for", they mean Vald, ...`. |
| Hearing | In a question, the newest leads are matched more loosely than other names ("Where's vault hiding?" -> "Vald"). |
| Saves | Rows carry the timeline: loading an older save forgets leads learned after it. The newest five are kept in play. |


Both are on with `MANTELLA_LIVING_WORLD=1`. Switch either off with `set MANTELLA_LW_MOOD_METER=0` or
`set MANTELLA_LW_QUIET_CHATTER=0`.

| Part | Where | What it does |
| --- | --- | --- |
| Mood tag | `mood.py` | Each NPC's prompt asks them to open every reply with `<mood wary 4>`: a feeling word and 0 (furious, hostile) to 5 (calm) to 10 (delighted). The tag is cut from the streamed reply before it is split into sentences, so it is never voiced, subtitled or kept in the history. No extra AI call |
| Storage | `emotion_state` | The latest mood per NPC. A conversation within half a game day starts from it ("still feeling annoyed"); a mood stored after the loaded save's time is ignored |
| Meter | `mantella_lw_mood` on the NPC's line | When the mood changes, the line carries text such as `Gerdur: wary [====------] tipsy` (drink stage added when not sober). Mantella-Spell shows it as a notification |
| Quiet chatter | `mantella_lw_quiet_chatter` on the start reply | Mantella-Spell turns off vanilla hellos, idle chatter, NPC-to-NPC small talk and comments on the player's actions until the conversation ends (game settings, restored afterwards and on load) |

A mood never changes a relationship or what an NPC is willing to do with their body.

## NPC tasks and shared work (W1: server side)

On with `MANTELLA_LIVING_WORLD=1`. Switch off with `set MANTELLA_LW_TASKS=0`. A separate subsystem
(`work/`): it reaches relationships, memory and gossip only through events, and never touches romance
tables or attraction. No AI call is made for it.

| Part | Where | What it does |
| --- | --- | --- |
| Templates | `work/data/riverwood_work.json`, `work/data/whiterun_work.json` | Real needs per person: Gerdur needs 10 pieces of firewood split and stacked for the mill from Last Seed to Sun's Dawn (Hod and Faendal cannot keep up). Alfhild Battle-Born and Severio Pelagia pay for help bringing in the harvest (leeks, wheat, gourds handed over; no deadline until the game reports hand-overs). Months, working hours, outdoor weather, who she would ask, pay, size, deadline, cooldown. A giver outside the social seeds is written as `Skyrim.esm:0x00013BB0`. Edit freely |
| Agreeing in words | `work/words.py` | The player offers help ("I'll help you if you need it", "count me in", or "of course" to "would you help with the harvest?") and the NPC's next sentence takes it up ("Thank you! That would be a great help"): the task is recorded as agreed even though nobody called AgreeTask, and the game shows "Agreed with Alfhild: ...". If the giver has a template but no open need yet, it opens on the spot. Off on its own with `set MANTELLA_LW_TASK_WORDS=0` |
| Store | `work/tasks.py`, migration 007 (`task`, `task_change`, `v_task`) | States available, offered, accepted, in progress, paused, completed, failed, expired; every step is a `task.*` world event and a change row on the save timeline, so an older save rolls tasks back |
| Upkeep | `work/needs.py` | At conversation start: opens a need when the season fits and the giver is free, lapses needs nobody took, expires missed deadlines, pauses outdoor work at night or in rain and resumes it |
| Prompt | `work/prompts.py` | "Work on Gerdur's mind": the need and why, the pay, that the player may say no; or how far the agreed work has got; or how it ended in the last 3 days. Asks only during working hours, in fit weather, someone she trusts enough, and not again within a day of a no |
| Actions | `actions/task_*.json` | AgreeTask (player clearly agreed: records a `promise` and the deadline), CheckTask (she looks it over; only real progress counts), ReleaseTask (player backs out, or she calls it off). Server only; the game needs nothing |
| Progress | `work/progress.py` (`work` consumer of the event processor) | `item_given` events (W2 game side: items handed to the giver) count toward the need; reaching it completes the task |
| Consequences | `work/consequences.py` | Done: trust, affinity, respect, familiarity up for the giver toward the worker (more with admiration when on time, more than asked, in good moods; less after rough handling), a first-person memory, a `favor` obligation, and a `helped` claim that gossip spreads. Let down: trust and respect down, harder each time, half as much for backing out openly, a `let_down` claim. After 2+ let-downs with low reliability, nobody asks again and says why |
| Who wants a word | `mantella_lw_wants_a_word` on the start reply | `Name|plugin|base id;...` of people with work they would offer the player now (read by the game's approach step in W2) |
| Developer tool | `python -m livingworld.work.dev --db <world>.sqlite <command>` | `list`, `templates`, `show`, `explain Gerdur`, `create`, `offer` (forced, next conversation), `give`, `complete`, `fail`, `deadline --in`, `advance --days`, `reset`. Refuses to write while the Mantella server runs |

## VR performance monitor (diagnostics)

Off unless you set `MANTELLA_LW_PERF=1` (works with or without `MANTELLA_LIVING_WORLD=1`). It only watches:
it runs in the server, outside the game, and changes nothing the server or the game does. Every half second
(`MANTELLA_LW_PERF_INTERVAL` to change) it writes one JSON line to
`<save folder>/data/livingworld/perf/perf-<date>-<time>.jsonl`.

| Measured | Where it comes from |
| --- | --- |
| CPU frame interval, GPU time per frame, reprojected and dropped frames | SteamVR's own frame timings, read as a background OpenVR app. Needs `pip install openvr` in the server's Python |
| Main-thread responsiveness | A harmless `WM_NULL` sent to the game window and timed, plus Windows' own "not responding" check. A frozen main thread never answers |
| Game memory, page faults, CPU; free memory | `psutil` (optional) |
| Pending LLM calls (waiting or in flight), background jobs running | Counters in the LLM client and the job worker (`perf/stats.py`) |
| Game requests and the slowest one; perception records by type | Counters in the `/mantella` route and `perceived()` |
| Each NPC hold: HIGGS grab/drop events, repeats ignored, how late script ticks ran | `type=perf` records from the game (Mantella-Spell performance probe, see `perf/game_records.py`); they never reach memories |

When the main thread stops answering it logs one warning when the stall starts and one when it ends.
`python -m livingworld.perf.report <file.jsonl>` compares 30 s before each hold, the hold and 30 s after,
lists every stall, and names the likely source: rendering, main thread (engine, physics), scripting, AI
processing, memory, or a mix. The game sends its hold markers with its next request, so talk to someone
after a test hold.

### Upstream patches

| File | Change |
| --- | --- |
| `src/http/routes/mantella_route.py` | Optional traffic recording (does nothing unless `MANTELLA_RECORD_TRAFFIC` is set); request timing for the performance monitor; the diary read request, answered outside the conversation lock |
| `src/llm/client_base.py` | Counts LLM calls waiting or in flight for the performance monitor; records each call's tokens and cost (AI cost logging) |
| `src/actions/function_manager.py` | Also loads `livingworld/actions/*.json` (does nothing unless `MANTELLA_LIVING_WORLD` is set) |
| `tests/conftest.py` | Registers the `baseline_behaviour` test marker |
| `src/output_manager.py` | Hands each turn to the Living World when it is on (group turns), refuses synthesis in the wrong voice, keeps the "generating" flag up across a multi-speaker turn, and cuts mood tags out of the streamed reply |
| `src/conversation/context.py` | `focused_on(character)`: a copy of the context holding only the player and one NPC, for building that NPC's own prompt |
| `src/actions/function_manager.py` | Skips actions marked `living_world` unless `MANTELLA_LIVING_WORLD` is set |
| `src/game_manager.py` | Calls the Living World hooks at conversation start, on each request's context (perception records), each spoken line (plus its mood meter), player input, actor changes and conversation end, adds the quiet-chatter key to the start reply, answers the game's diary read request, and wraps Mantella's memory with the recall (does nothing unless `MANTELLA_LIVING_WORLD` is set) |

## Body language, step 1 (BL1): proximity and gaze

NPCs notice where you stand. The game reacts on its own, at once, from a small "expression profile" the
server sends for each NPC in a conversation (comfort distance, how readily they hold your gaze, how
guarded they get, whether they step back). It reports what you did as `type=presence` records; the server
turns those into short-lived feelings and tells the dialogue model, in neutral words, what the NPC noticed.
Mantella-Spell's `MantellaRepository.psc` holds the game side.

| Piece | File | What it does |
| --- | --- | --- |
| Records | `bodylang/presence.py` | `approach`, `crowd`, `backed_off`, `weapon`, `stare`: only ever about the player and one NPC |
| Feelings | `bodylang/state.py` | irritation, unease, fear, embarrassment (0..1) and a "crowded" count, each fading with a half-life in game minutes, stored in `emotion_state.mood_json` under `body` beside the mood meter |
| Appraisal and profile | `bodylang/presence.py` | Rules only: the same moment moves each NPC differently by traits (`personal_space`, `anxiety`, `temper`, `bold`, `warmth`, `reserve`, `dominance`) and by how they see you |
| Dialogue | `integration.py` | What the NPC noticed goes into the first prompt, or as an in-game event on your next line; each thing is told once |
| Mood clamp | `bodylang/presence.py` | The mood tag the model writes moves at most 2 points a turn, and fresh fear or irritation caps it |
| Loop guards | `bodylang/__init__.py`, `harness/bodysim.py` | NPCs never react to each other's body language; an NPC's own step back never counts as you leaving; cooldowns and a per-minute cap. `tests/livingworld/test_bodylang.py` checks a model of the game's rules settles |

`MANTELLA_LW_BODY_LANGUAGE=0` turns all of it off (the game hears it with the conversation start reply).

**Conversation states (game side only).** While a talk is on, the game already knows from Mantella's own
requests whether it is your turn (mic open or typing), your words are on their way and the reply is being
worked out, or an NPC is speaking. While you talk, NPCs within 4 m look at you: attentive ones (gaze 0.35+)
hold your gaze, shy ones glance at you every few seconds. While the reply is worked out, one reserved NPC
(gaze below 0.6) per turn looks away for 1.5 s, at most every 15 s each. When an NPC line arrives it all lets
go, before Mantella turns heads between speakers. Only `SetLookAt`, `ClearLookAt` and `SetHeadTracking`,
each called once per change; nothing for NPCs riding, down, getting up or in an OStim scene; nothing sent to
the server and no AI call. No idles or facial expressions yet (no verified idle or expression call for it).
`MANTELLA_LW_CONV_ANIM=0` turns only this off (`mantella_lw_conv_anim_on` in the start reply).

**Face test command.** Say "debug face happy" (or neutral, angry, afraid, sad, surprised, puzzled,
disgusted; add "on Hod" for someone else in the talk, or a number for strength, default 80) and the NPC
holds that face for 5 s through Skyrim's own `SetExpressionOverride` (the "Mood" faces), then it is cleared.
Also cleared when the talk ends, on a load, or when an OStim scene takes the NPC. Use it to check that the
face changes in VR and that the next line still moves the mouth. Off: `MANTELLA_LW_FACE_TEST=0`
(`bodylang/face_test.py`).

### Step 2 (BL2): VR gestures

In VR the game reads your right hand and headset through VRIK (0.8.x) and recognises a few gestures. Each
one goes to the NPC you made it to as a presence record, like the rest:

| Gesture | How the game reads it | What the NPC is told |
| --- | --- | --- |
| `wave` | right hand at head height moving side to side | you waved at them |
| `nod`, `shake` | headset bobbing up and down, or side to side, while you stand still | a silent yes or no (told only within 2 game minutes) |
| `point` | right arm held out still, index finger off the trigger | who you pointed at (`about=`) |
| `beckon` | right hand out in front, fingers curled in (grip) twice | a "come here" gesture; the NPC decides |
| `hands_up` | both hands above your head | a surrender; it calms fear and anger a little |
| `thumbs_up`, `thumbs_down` | grip and trigger held, thumb off the stick and buttons, thumb pointing up or down | a thumbs up or down |

`MANTELLA_LW_GESTURES=0` turns gestures off; `MANTELLA_LW_GESTURE_NOTICES=0` stops the game showing a
notice for each gesture it recognised (shown by default while the thresholds are tuned in game).

### Handshake, salute and adult gestures

Three more groups, read in the same VRIK tick but each behind its own switch, independent of
`MANTELLA_LW_GESTURES` (so the set above can stay off while these are on):

| Gesture | Switch | How the game reads it | What happens |
| --- | --- | --- | --- |
| `handshake` | `MANTELLA_LW_HANDSHAKE` (on unless `0`) | open right hand (grip let go) held out still toward someone within 1.8 m, about waist height | someone willing (not hostile, not disliking you, not guarded, not fighting, sitting or in a scene) holds out their hand (IdleGive, Skyrim.esm 0x0B5E20; Skyrim has no handshake animation); for 8 s a HIGGS hold on their hand is an agreed handshake (`consent=handshake`, remembered as "shook my hand") |
| `salute` | `MANTELLA_LW_SALUTE` (on unless `0`) | flat hand at the brow, or a fist over the heart, held still | a guard returns it (IdleSalute, Skyrim.esm 0x0B240C); the NPC is told either way |
| `stroke` | `MANTELLA_LW_ADULT_GESTURES` (off unless `1`) | closed right hand at your own groin moving back and forth; five strokes make one | the NPC you face is told, in plain words; `n` counts sets in a row |
| `point_down` | `MANTELLA_LW_ADULT_GESTURES` | index finger pointing down at your own groin | the NPC's eyes follow it for 2 s, and they are told |

The adult two are adults only (the game never sends one about a child, and the server drops any that
come), never during an intimate scene, and only ever tell the NPC what happened. The prompt says how they
take it is theirs alone (their personality, boundaries and how they feel about you) and that it obliges
them to nothing; nothing is started or agreed because of them. Modest, reserved people are the most
embarrassed; someone close to you much less; someone hostile is annoyed.

## Intimate scenes (OStim)

NPCs know when an OStim scene is running, who is in it and what is happening in it (kissing, sex, spanking
and so on, from OStim's own action types), and remember it afterwards as a scene. While the player is in a
scene with someone, Mantella-Spell counts the player's hands on that partner (HIGGS grabs) and slaps on them
into the scene instead of sending them as grabs and hits: no "pulls away" reaction, no guard, no grab or
assault gossip, no drop in how decent or gentle they think the player is. Grabs and hits outside a scene, or
on anyone who is not the player's partner in it, are handled exactly as before.

| Piece | File | What it does |
| --- | --- | --- |
| Records | `perception/records.py` | `type=scene`: `via=end` once per finished scene, `via=now` in the `mantella_lw_scene` snapshot with every request |
| Memories | `intimacy/scenes.py` | Each NPC in it remembers it as shared ("the grabbing and the slaps were part of it, not violence"); a little intimacy and affinity, never trust or attraction. Bystanders who saw it remember it, and the claim is `caught_with`, so a partner reacts as to an affair. Clothes coming off for it (`attire` with `via=scene`) make no "naked" memories |
| Forced scenes | `intimacy/scenes.py` | A scene an animation pack tags `aggressive` is remembered by the person it was done to as being forced (large loss of trust); bystanders remember an assault (claim `forced`). Stock OStim has no such scenes |
| Dialogue | `integration.py` | While a scene runs, each NPC in it is told what is going on and that touching, slaps and rough play are part of it (and that they can still say if something is too much); bystanders who can see it are told so |
| The player's size | `intimacy/size.py` | When the player is a man with The New Gentleman, the game sends the scale TNG gives his genitals; women in the scene with him notice it (5 inches or less unimpressive, more impressive, and thin under 4.25 around or thick from 5.25) in the scene's prompt and remember it. `MANTELLA_LW_TNG_LENGTH_IN` (default 6.0) and `MANTELLA_LW_TNG_GIRTH_IN` (default 4.75) say what TNG's medium size measures with your BodySlide build |

| Witnesses | Mantella-Spell `LwSceneSample` | Every 4 s while any followed scene runs (the player's or one between NPCs), the adults near it are looked at and the best view each had is kept, so someone who walked in and out still saw it. Uses Papyrus Extender's `FindAllReferencesWithKeyword` (falls back to Mantella's five nearest) |
| Betrayal | `intimacy/scenes.py`, `intimacy/common.py` | A witness whose spouse or partner (seeded spouse, or a romance bond short of an affair) is in the scene with someone else remembers it as a betrayal, loses trust in the partner and liking for the other; live, they are told it is their own partner |
| Climax | `intimacy/climax.py` | `type=climax` from OStim's `ostim_actor_orgasm`, with the scene's acts at that moment: where a man's climax landed (face, chest, inside, body; the way OCum places it, guessed, not read from OCum). Remembered by both, and by bystanders who saw it. Afterwards, for up to 4 game hours or until that person bathes or swims, people around notice it where it shows (the face always; the rest only on someone with nothing on) |
| Arousal | `intimacy/arousal.py` | Rapid taps of the arousal key raise the player's erection with The New Gentleman's own `SOSBend` animation events; one lone tap lets it go down; it fades by itself after 2 minutes. Seen only when the player has nothing on the body: witnesses remember it, and in a conversation each NPC notices it; women also take in his size, and how anyone reacts is their own. Noticing it never makes anyone more willing. `MANTELLA_LW_AROUSAL_KEY` (DirectX scan code, default 76 = NumPad 5, 0 off) |
| Covered eyes | `intimacy/arousal.py`, Mantella-Spell `Tools/LWCoverEyes` | The LWCoverEyes power darkens the player's screen (sound plays on) and sends `LivingWorld_EyesCovered`; NPCs around know the player cannot see but can hear |
| Once per scene | `intimacy/climax.py` | A long scene can climax many times. Every climax is still an event (payload `repeat` counts them), but each person remembers a climax by the same two people in the same scene once (the scene runs from the last finished scene on that OStim thread, at most 12 game hours back). Someone who walks in later still remembers it the first time they see it |
| Answering from the scene | `intimacy/scenes.py` `turn_note`, `src/conversation/conversation.py` | While someone in the conversation is in, or can see, a running scene, the player's line carries a short note saying so (in-game event), right next to the reply: the NPC answers from inside that moment, or reacts to what they see, instead of carrying on with the earlier topic. No note for the people in a forced scene; a bystander is told it looks forced |
| Seen along the way | `intimacy/scenes.py` `SceneSeers` | The game picks the end record's witnesses at the end, from wherever people stand then. The server keeps, per running scene (thread and people), the best view (line of sight, then nearest) each person had in the live snapshots, and adds anyone missing from the end record, or listed there without a view, to it and to that scene's climaxes. Kept in memory only, so a Mantella restart mid-scene forgets them |
| Still running at close | `intimacy/scenes.py`, `integration.py` `_store_running_scenes`, migration 014 | The game only sends a scene's end record with its next request; when no request follows, the scene was lost (2026-11-11). Now, when a conversation closes while the last snapshot shows a scene, that scene is stored from the snapshot (payload `ongoing`, no length yet) with everyone who saw it. When its end record (or a later close) for the same thread and people arrives within 12 game hours, it completes that event instead of adding another: acts, touches, slaps, climaxes, length and the end record's key; only people with no memory of it yet (newcomers) get one. Migration 014 lets only such an `ongoing` event be changed; every other event stays append-only |

`MANTELLA_LW_INTIMACY=0` turns it off (the game hears it with the conversation start reply, and then sends
grabs and hits as before). Children are never part of any of it: not in a scene, not as a witness.

### Caught in the act, decency, wandering eyes

| Piece | File | What it does |
| --- | --- | --- |
| Walking in | `intimacy/confront.py`, `intimacy/scenes.py`, Mantella-Spell `LwConfront` | The start reply lists every couple (`mantella_lw_couples`, "Hod\|Gerdur": spouses and courting, dating, partners or betrothed bonds; vanilla lovers count too in game). A witness with a clear view of their own partner in a scene, within 10 m, confronts them: they join the running conversation, or one starts with them, the couple and the player (when near). Once per scene, at most once every 2 minutes. The witness is told they walked in and do not stay silent; the partner in the scene is told who caught them. How either reacts is their own. Forced scenes are not confrontations |
| Not letting it go | `intimacy/confront.py` | For 4 game days after, the witness's prompt says what they saw; within the first day, with their partner or the other person present, they bring it up |
| Decency | `guard/decency.py`, `actions/decency_fine.json`, Mantella-Spell `LwDecencyTick` | The player has had nothing on the body slot for 5 s outside water, a scene or their own house, no conversation is running, and a guard within 35 m can see them (Papyrus Extender, else every person in the player's cell): the guard runs over (`react` record `via=decency`) and a conversation starts. The first time in two days a warning; after that a 20 gold fine the player can pay on the spot (the guard's PayFine: the game moves the gold, as much as the player has, `mantella_lw_fine_gold`), or, refused, ReportCrime. A thane of the guard's hold is asked with deference ('my Thane') and never fined. At most once every 2 minutes |
| Wandering eyes | `bodylang/peek.py`, Mantella-Spell `LwBodyPeek` | A sixth field in each woman's body-language profile: how readily her eyes drift to a naked player (attraction, liking, familiarity, her mood, bold or reserved nature; fear, dislike and irritation stop it). The game makes her glance at his groin for about 1.5 s now and then while he is naked, has TNG's bone and is within 6 m, also mid-conversation, and sends `presence` `what=peek` so her next line knows she looked (no feelings change). Never makes anyone more willing |

Off switches: `MANTELLA_LW_CONFRONT=0`, `MANTELLA_LW_DECENCY=0`, `MANTELLA_LW_PEEK=0` (peek is also off with body
language off). Each reaches the game with the conversation start reply.

### Outfit manager: followers stay dressed through doors and loads (`perception/outfit.py`)

Skyrim puts a follower back in her default outfit whenever her 3D loads again (a door, fast travel, a save
load). Gear the player gave her comes off, and if her own outfit pieces were taken she walks out naked
(Lydia leaving Breezehome). The game side (Mantella-Spell `MantellaRepository` `LwOutfit*`, on the regular
2 s check) watches each adult follower (the vanilla follower quest's alias, plus player teammates PO3 finds
nearby; up to 8), snapshots the playable armor she wears every 4 s while she is dressed and settled, and
for 20 s after she or the player changes area (interior cell or worldspace, or a fast-travel jump), after
her 3D loads again, after a load and after a dismissal, puts back on every snapshot piece she still owns.
Still naked at the end of that window with nothing to put back: her base outfit is set again.

A deliberate undress (the Undress action or the undress yes/no prompt, an OStim scene) is left alone while
she stays where it happened; once she follows the player somewhere else the undress ends and she is
dressed again. Each re-dress of a naked follower shows "Lydia put her gear back on.", traces
`Mantella Living World outfit:` to Papyrus.0.log, and sends an attire record with `via=outfit` (the
server closes her naked state, no new memories).

Followers from Mantella's own Follow action (`giafac_following`) count too. A follower sent home stays
watched (household), and Lydia is watched whenever she is in the player's cell: when the player comes home
or loads, an undress from before the player left is over and a bare housecarl is dressed from her own
things. The Dress action uses the snapshot, then what she carries, and her base outfit only if still bare.

Dress from words (`dialogue/undress_words.py` `DressWatcher`): an NPC who says she is getting dressed now
("I'll get dressed now", "let me put my clothes on"), or whose first line agrees when the player has just
asked her to put her clothes on, gets `Dress` on that line when the reply did not call it (2026-11-21:
Lydia promised twice and stayed naked). Off: `MANTELLA_LW_DRESS_WORDS=0`.

Off switches: `MANTELLA_LW_OUTFIT_MANAGER=0` (whole manager), `MANTELLA_LW_OUTFIT_NOTICES=0` (keep it, no
notification). The game keeps the last values it was sent (on by default), so a change takes effect from
the next conversation.

### Surrender and the wingman (Salonia Carvain)

| Piece | File | What it does |
| --- | --- | --- |
| Begging to be spared | `social/surrender.py`, Mantella-Spell `LwSurrender`, the LWSaloniaSurrender plugin | The plugin watches the Carvain party (Dark Brotherhood wedding guests, quests WEDL03/WEDL04) and sends `LivingWorld_Surrender` once Plautis and the bodyguard are dead. The game stops Salonia fighting or fleeing, walks her to the player, queues `react` `via=surrender` (`party` = her husband, `d` = other dead, `killer` = `player` or `other`) and starts a conversation. She gets a lasting memory of it and starts terrified (mood 1). Her prompt: submit, beg for her life, offer to come along; Follow if the player agrees, Flee if refused or threatened, never Attack. For 30 game days after, a short line says how she came to be with the player (wary of a killer, grieving otherwise) |
| Wingman | `social/wingman.py` | Anyone who surrendered to the player insists on being their wingman: in a conversation with a woman she talks the player up and sets up openings. Bold, even lewd talk only when the woman is receptive (mood 7+, or attraction 0.4+), not spoken for, no guard is in the conversation and at most one other person listens; charm only in front of a guard or others; backs off from a cold woman (mood 3 or less) or one whose partner is standing there; nothing suggestive at all with a child present |
| Her yes is the action | `social/surrender.py` `FollowWatcher` | While the surrender is fresh, her line accepting to come along gets Follow added. Later, a survivor's "I will follow you" gets Follow when the player's own line just asked her to come ("Can you follow me?"), and her "As you wish, I'll wait at the house" gets Unfollow when the player told her to stop following or go home. Nothing if the player's line turned her away or her line refuses |

Off switches: `MANTELLA_LW_SURRENDER=0` (also turns the wingman off; reaches the game with the start reply as
`mantella_lw_surrender_on`), `MANTELLA_LW_WINGMAN=0`.

#### Side jobs in Whiterun: stealing and flirting for coin

`social/side_jobs.py`, marks in `social/data/side_job_marks.json`. Anyone who surrendered to the player (Salonia)
can be sent out, in Whiterun only:

| Step | What happens |
| --- | --- |
| Ask | The player says so ("go steal some jewellery", "flirt the guards for coin"), or picks the plugin's dialogue choice (game record `type=job via=ask task=theft\|flirt`). She agrees to scout first; hint "Salonia will scout Whiterun for marks"; her line carries `TravelTo` Whiterun Marketplace (after the conversation) |
| Scout | 6 game hours. Asked about it before then, she is still making connections |
| Propose | Next time she is alone with the player (or the player brings it up) she puts up to three marks to them: owner, place, what there is to take (30 gold or more), risk. The game shows them as numbered choices. A mark who caught her before is left out |
| Approve | "the first one", "Belethor", or the dialogue choice (`via=approve task=2`); "no, forget it" or `via=drop` calls it off. Nothing starts without a pick. Her next line carries `TravelTo` to the mark's place, so the player can follow and watch. "I'll keep him talking" = the player will cover |
| Job | Theft with cover: the player starts a conversation with the owner (without her) within a game day; better odds. Otherwise (and always for flirting) it happens 6 hours after the pick, the next time the player talks to her. The outcome is rolled once per job and sent as `mantella_lw_side_job_do` (`job\|kind\|ok/caught\|her name\|her ref\|owner\|owner ref\|min value\|max items\|gold\|bounty (always 0)\|bolo`); the game moves the real items or the coin to her pack and answers `via=loot task=<job> loot=Name:value;...` |
| Report | Next time alone (or asked) she tells how it went and offers the loot (Inventory). Memories: hers; the owner's when caught (trust in her drops, and in the player when they covered) or flirted with |
| BOLO | Nobody is ever wanted. A job nobody saw leaves no trace with the guards. A theft she is caught at puts out a lookout only: for 3 game days a Whiterun guard in conversation knows to watch for her (and that the player was keeping the owner talking, if so), eyes her and may question her, but never arrests, fines or attacks anyone over it. No crime gold |

Why she helps: the player makes her. When the player killed her party, each job makes her their accomplice, and
that is what keeps her quiet about the killings; her prompt says she is compelled, not eager.
She never brings any of it up in front of others; asked there, she keeps it short and vague. All stages are
`side_job` world events, so loading an older save rolls the job back. Off: `MANTELLA_LW_SALONIA_JOBS=0` (start reply
key `mantella_lw_side_jobs_on`). The game side (Mantella-Spell orders and records, plugin dialogue choices) is
a separate step.

### Mantella's own summaries roll back with the save

Mantella keeps a summary file and a transcript per NPC, outside the database. Loading an older save hid Living
World memories but not those: Salonia remembered a Whiterun conversation after a reload (2026-11-11).
`memory/summary_timeline.py` (migration 015) notes each summary line, each new resummary file and each kept
transcript with the timeline and game time it was written on; reading leaves out what the current save cannot
see (lines and transcripts never noted are kept; a resummary from after the save is passed over for the newest
file it can see). Nothing is deleted, so loading the later save brings it back. `MANTELLA_LW_SUMMARY_ROLLBACK=0`
switches it off.

### A new reference of a known NPC

`store/rebind.py` (migration 016): the LWSaloniaSurrender plugin swaps Salonia's road-encounter reference (deleted
by the game later) for a persistent copy and Mantella-Spell queues `type=rebind` (`actor` the copy, `target` the
old reference). Before anyone is registered, the copy becomes an alias of the old `npc_id` (`npc_ref_alias`) and
Mantella's own folder for the old reference (summaries, transcript) is copied to the copy's folder name. Both
references keep resolving to her, so older saves work too.

## Memory when talking again

Each conversation is turned into each NPC's own memories and facts by a background extraction call. Before
this, that call used the spoken-reply settings (`max_tokens` 250 and the `#` stop sequence in
`llm_params`), so its JSON was often cut off, and memories written as plain sentences were thrown away:
across 127 conversations NPCs kept 8 memories of what was said. Recall also showed only the 8 newest
memories, so a run of grabs pushed every memory of what was said out of the prompt.

| Piece | File | What it does |
| --- | --- | --- |
| Reply length | `src/llm/client_base.py` (`background_request_call`), `integration.py` | Extraction gets its own `max_tokens` (`MANTELLA_LW_EXTRACT_MAX_TOKENS`, default 1500), low temperature, JSON mode (asked again without it if the service refuses), no stop sequence, and does not wait on the dialogue lock, so it never delays an NPC's reply |
| Mending | `memory/extraction.py` | A cut-off or sloppy reply keeps every complete entry; memories as plain sentences are kept; an unusable reply is asked for once more straight away; a fact given the wrong line number is matched to the line by that speaker that really holds it (nothing unsaid is accepted); memories come first in the reply and are asked to be specific |
| Recall | `memory/recall.py` | Six slots for memories of what was said and six for things seen or done, by importance and recency; the same thing repeated is shown once with a count ("18 times, most recently yesterday") |
| Recap | `memory/recall.py` | When the player talked to this NPC in the last 2 game days, the last 8 lines of that conversation go into the prompt word for word, so talking again picks up where it stopped, even before extraction has run |
| Backfill | `memory/backfill.py` | Past conversations (in the current timeline, up to 60) that left no memory of what was said are extracted once more at start-up, each only once. They add memories and facts, never gossip, and never replace a fact learned later. `MANTELLA_LW_MEMORY_BACKFILL=0` skips it |

`MANTELLA_LW_MEMORY_BOOST=0` turns the reply-length, retry, line-matching, recall and recap changes off. The
reply mending stays on: it only keeps what the old code threw away.

### Planted memories: telling an NPC by hand

`memory/plant.py` writes what one NPC knows and feels into one playthrough's database, for things the game
did that Living World never saw (Fralia Gray-Mane, 2026-11-12: Thorald was freed from Northwatch Keep and
moved somewhere safe, and she is now very fond of the player and drawn to him). A Mantella character override
would change the NPC in every playthrough; this changes only the one world.

    python -m livingworld.memory.plant --world <data/livingworld/World.sqlite> --conversations <data/Skyrim/conversations> plant.json [--dry-run]

The file lists memories (first person), feelings toward the player as target values (affinity, trust,
respect, admiration, fear, suspicion, attraction, familiarity), opinions as target standings
(`social/reputation.py` domains; one brought near 0 drops the opinion it formed), facts that replace older ones
with the same name, and a paragraph for her Mantella summary file. Everything is written at one game moment
(by default just after her newest memory) on the oldest timeline of the current save's chain that holds it, so
later saves see it and an older save does not, like anything else she lived through. Running the file again
changes nothing. Example: `memory/plants/ZacharyLex1_fralia.json`. Close Mantella first.

Attraction is a feeling, not an action. Recall now names it in the "How I feel about ..." line ("I find them
attractive" from 0.3, "I'm strongly attracted to them" from 0.6) with "Wanting someone is not a yes: I decide
each time"; consent (`social/consent.py`) and touch consent still decide every time. For a woman with a
personality profile (ME#72), `personality/prompt.py` reads the same attraction value.

## Guard names: generic guards show their own name

Generic guards already get a stable personal name when the player first talks to them (`guard/profiles.py`,
table `guard_profile`, keyed by the guard's reference ID and not on the timeline). The game now shows it:
"Whiterun Guard" over the crosshair, in subtitles and in notices becomes, say, "Gunnar". With the fog on, only
once the player has learned it (the guard says it, someone here says it, or the player calls the guard by it;
stored in `name_known`, so an older save forgets it). With the fog off, as soon as the guard has a name.

Identity does not change: the game still sends "Whiterun Guard" to Mantella (`LivingWorldFog.RealName`), so
the npc row, voice binding, summaries and memories stay where they were. Code in `guard/names.py`; keys
`mantella_lw_guard_names_on`, `mantella_lw_guard_name_ids`, `mantella_lw_guard_names`. Needs the matching
Mantella-Spell build. Off with `set MANTELLA_LW_GUARD_NAMES=0` (the game puts "Whiterun Guard" back).

## Fog: names and places unknown until told

On with `MANTELLA_LIVING_WORLD=1` and the matching Mantella-Spell build (`LivingWorldFog.psc`). Switch off with
`set MANTELLA_LW_FOG=0` (the game then shows every name again). No extra AI call. Code in `livingworld/fog/`,
tables in migration 012 (`name_known`, `place_known`, `npc.stranger_label`), all on the save timeline.

| Part | Where | What it does |
|---|---|---|
| Strangers | game (`LivingWorldFog.psc`) | A named adult NPC the player has not met shows as "Nord woman" over the crosshair and in subtitles (`SetDisplayName`). Generic NPCs and children never change. Everything sent to the server uses the real name, so memory and actions still work |
| Learning names | `fog/names.py`, `fog/service.py` | The player learns a name when the NPC says it in a line, when someone in the conversation names a person who is there, or when the player says it. An NPC learns the player's name when the player introduces themselves ("my name is", "call me Wolf": an alias is kept as what that NPC calls them), when someone present who knows it says it, or through gossip about the player |
| Prompts | `integration.py` | Each NPC is told whether the player knows their name (introduce yourself when it fits) and whether they know the player's (never say it until told). Names learned mid-conversation reach the model as notes with the player's next line. Memories and Mantella summaries read "the stranger" for an NPC who was never told the player's name |
| Hints | `social/hints.py`, `social/claims.py` | Overheard hints call people the player has not met "a Nord woman"; what an NPC heard about the player calls them "a stranger" until they know the name |
| Places | `fog/places.py`, `fog/data/map_markers.json` | A place an NPC names gets its map marker added for the player (not visited), once per timeline. The list comes from the game's own masters via `fog/extract_map_markers.py`; names shared by several markers are left out |
| Existing saves | migration 012 | Everyone the player already talked to through Mantella counts as met, both ways |

An older game build sends no descriptions, and then nothing changes: no prompts about names, no hidden names.

## Diaries

People the player spends time with keep a private diary the player can find and read in the game. On with
`MANTELLA_LIVING_WORLD=1`; switch off with `set MANTELLA_LW_DIARY=0`. The book itself is the LWDiary companion
plugin (Mantella-Spell `Tools/LWDiary`) plus two small hooks in `MantellaConversation.psc`. Code in
`livingworld/diary/`, tables in migration 013 (`diary_entry`, `diary_read`), all on the save timeline.

| Part | Where | What it does |
|---|---|---|
| Who | `diary/service.py` | Any adult NPC who was in at least `MANTELLA_LW_DIARY_MIN_TALKS` (default 5) conversations with the player. Children never. The start reply lists the participants who keep one (`mantella_lw_diary_ref_ids`, `_npc_ids`, `_titles`); the game gives each a book "Gerdur's Diary" (with fog on and the name unknown: "Nord woman's Diary") |
| Writing | `diary/service.py`, job `diary_entry` | After a conversation, each keeper in it (re)writes that day's entry with the background model, from their own memories of the day, what they were told, and how they feel about the player. The first entry looks back over the most important memories so far. A day is rewritten only when there are new memories, at most `MANTELLA_LW_DIARY_REWRITES` (default 3) times. One short call (JSON reply) per entry |
| Prompt | `integration.py` | A keeper knows they keep a diary and would be upset if it were read |
| Reading | `src/http/routes/mantella_route.py` | The game's request `mantella_lw_diary_read` (outside any conversation, not behind the conversation lock) gets the newest six days as pages, newest first. It never answers with an error reply |
| Caught | `diary/service.py` | If the owner saw the player reading it: a memory ("I caught Torvar reading my diary"), trust -0.25, liking -0.15, suspicion +0.25. Others the game saw watching: a memory and a little suspicion. Stored as a `diary.read` world event |

## Asked-for joins, where the NPC is, and tool-call guard actions

Three fixes from the 2026-11-10 play session. All server side, no compile.

| Part | What it does | Off |
| --- | --- | --- |
| Asked-for joins (`dialogue/joins.py`) | Mantella's AddToConversation tool call is kept only for the people the player's own last line names (full name, first name, or the role for a generic NPC: "guard!"), or for everyone the AI picked when the player calls a group ("everyone", "all of you", "join us"). A separate tool-calling model was adding everyone nearby, a cow included, on the first line of nearly every conversation. | `MANTELLA_LW_ASKED_JOINS=0` |
| Where you are (`dialogue/place.py`) | One prompt block: outdoors (the game sent weather with the start of the conversation) means "out in the open, not inside your shop or home"; indoors names the place, or says the building is unknown when the location is just the town. A later "(The location is now ...)" note still wins. | `MANTELLA_LW_PLACE=0` |
| Held actions (`integration.action_only`) | A tool call reaches the game as an action-only reply before the NPC speaks. EnlistRecruit, ReportDuty, PayWages and PayFine are now held and handled with that NPC's next spoken line, so the uniform, wages and fines are handed over (they ride on a line). Before, only the 'EnlistRecruit:' text prefix worked. | (follows `MANTELLA_LW_GUARD` / `MANTELLA_LW_DECENCY`) |
| First orders on enlisting (`guard/service.py` `first_orders`) | The prompt is written when a conversation starts, before the player enlists, so the superior knew of no duty and made one up. Now, on the player's next line after EnlistRecruit, if their superior (Caius) is in the conversation, the first duty is given by the usual rules (training step 1 for a Recruit) and added to that line as a note, with its on-screen notice. | (follows `MANTELLA_LW_GUARD`) |
| Enlisting by word (`guard/enlist_words.py`) | A guard leader who says they take the player on ("I'll enlist you", "welcome to the guard", "here's your armour") without the EnlistRecruit prefix or tool call still enlists them: the action is added to that sentence and the guard's rules decide as usual. Never on a question, refusal or condition. | `MANTELLA_LW_ENLIST_WORDS=0` |

## Barracks banter: bully guards and gossips

`guard/banter.py`, server side only, no compile. Off with `MANTELLA_LW_GUARD_BANTER=0` (follows `MANTELLA_LW_GUARD`).

| Part | What it does |
| --- | --- |
| Temperament | Each generic guard gets one the first time it is needed, kept in `guard_profile.traits_json` (not on the save timeline): bully about 1 in 12 (at least one per twelve met), gossip about 1 in 7, else plain. Picked by a hash of who they are. Leaders are always plain |
| Heckling | A bully heckles the player only when the conversation **starts** with just the player and that guard (never when the guard joins a running conversation), the player serves in that guard, is on duty (a routine or training duty in hand, or wearing their own guard's uniform), is Guardsman or below, and has no incident duty or prisoner escort under way. At most once per bully per 4 game days, once per 1.5 days across all bullies, and only half of eligible conversations. Words only: no blows, threats or accusations, never holds the player up, drops it at once for real trouble or an order. Stored as a `guard.heckle` event (rolls back with the save) |
| Gossip | A gossip guard trades town rumours and passes on guard news about the player from the last 10 days (enlisted, trained, promoted, commended, reprimanded, arrests, a wrongful arrest, a bully's heckling), two items at a time, each once (`guard.gossip_told`), and warns a member about the bullies by name |
| Test | "debug guard bully" / "debug guard gossip": the next guard you talk to alone heckles you (if on duty) / gossips |

## Guard duty in the journal: on show until the shift is over

`guard/hud.py` + Mantella-Spell `MantellaConversation.LivingWorldGuardDuty` + the companion plugin `LWGuardDuty.esp`
(Mantella-Spell `Tools/LWGuardDuty`). Off with `MANTELLA_LW_DUTY_HUD=0` (follows `MANTELLA_LW_GUARD`).

| Part | What it does |
| --- | --- |
| Camp marker | A bandit camp duty also puts a compass marker on the camp's map marker (`mantella_lw_duty_hud_target_id`/`_plugin`, alias `Target`, LWGuardDuty 0.3.0) until the fight there is on record. Off with `MANTELLA_LW_DUTY_MARKER=0`. "debug guard incident camp valtheim" opens a camp raid at that camp (others of its kind nobody took go cold) |
| Journal quest | "Guard Duty" starts when the superior gives a duty. Objective: the duty and the shift's end, e.g. "Stand watch at the main gate until 2:00 pm (3 h left). Be seen at your post" (training steps and trouble too) |
| Reminder | The objective pops up again every `MANTELLA_LW_DUTY_HUD_EVERY` real seconds (default 180; 0 = only when it changes), with the time left |
| Report back | Once it may be reported (seen at the post and half the shift gone, or dealt with): "You may report back to Commander Caius", with a compass marker on them |
| Shift over | The game keeps the clock between conversations: the duty objective is ticked off (failed if never seen at the post) and "Shift over: report back to ... by 2:00 am" shows; past that it fails and the quest closes |
| Settled | Reported, missed or dropped: the server sends task 0 with `done` / `failed` and the quest ticks off or fails what is showing, then closes. Sent with an NPC line when it changes and once per conversation, so a loaded save is put right |

## Complainants remember reporting trouble

`guard/incident.py` (`complaints_by`, `remember_complaint`) + `guard/service.py` `_complaint_lines`. Part of guard careers
(off with `MANTELLA_LW_GUARD=0`). Data per incident in `guard/data/whiterun_duties.json`: `complainants`, `complaint`,
`memory`, `losses`, `culprit_looks`.

| Part | What it does |
| --- | --- |
| Who | The townsperson named in the order ("Carlotta Valentia had a purse snatched...") is stored on the `guard.incident` event, with what they lost and the glimpse they caught of the thief (never the name). Hulda now sends word about Bannered Mare brawls the same way |
| Memory | They remember going to the guard, in their own words, dated when it happened: written as the incident opens if they are known to the world, otherwise the first time they talk. Once per incident, and it rolls back with saves |
| Prompt | While it is open, or up to 3 days after it ends: what happened, what was lost, what they saw. If the player is the guard sent, they recognise it is about their complaint and help; after the player's arrest they are grateful; if it went cold, they are sore about it |
| Older incidents | Opened before this: the complainant is read from the order's wording |

## Touch consent: a hug the NPC agreed to is not a grab

An NPC can agree in the conversation to being hugged or touched, and then it reads as what it is. Code:
`livingworld/touch/`, `actions/touch_allow.json` / `touch_withdraw.json`; game side Mantella-Spell
`MantellaRepository.psc` (LIVINGWORLD PATCH: touch consent) and `LivingWorldPlanck.psc`.

| Piece | What it does |
| --- | --- |
| Agreeing | `AllowTouch` (`touch`: hug, hands, back, neck, face, butt, chest, anywhere; optional `minutes`) when the NPC says yes in character. Because the model often answers in words only, `touch/words.py` also turns the player asking ("can I hug you?", "may I hold your hand?") and the NPC's plain yes ("Of course, come here."), or the NPC's own offer ("give me a hug", "take my hand"), into `AllowTouch`. `StopTouch`, or the NPC saying "stop that" / "hands off", takes it back. Every answer is written to `consent_decision` (kind `touch`) |
| Never read | Gifts, gold, rank, how often the player asked. A drunk NPC cannot agree to butt, chest or anywhere. Children are left out |
| To the game | `mantella_lw_touch_allow` ("Name\|hug,hands\|minutes") and `mantella_lw_touch_withdraw` on the NPC's line. The game keeps it for the conversation and 3 minutes after (or the minutes named) and drops it on every load |
| In game | PLANCK leaves them alone (`PLANCK.AddAggressionIgnoredActor`: no "stop that", no shove, no growing anger), no pull-away reaction or guard stepping in, no body-language step back or folded arms. A hug has them open their arms (`IdleCO2Ceremony1Welcome`); the VR gesture `open_arms` (both hands wide at chest height) toward someone who agreed has them open theirs, toward anyone else it is a hug offered (a `presence` record) |
| Remembered | Grab records carry `consent=<kind>`: the person remembers it warmly ("Torvar hugged me ..., as I had agreed"), onlookers as friendly and welcome (a partner seeing intimate touches minds), gossip says "hugged" / "held hands with" / "was getting close and personal with", never "grabbed". Work quality does not count it as rough |
| Going further | A hand on a sensitive place outside the agreement (`consent=breach`, `allowed=`) ends it on the spot and is remembered as worse than a grab: they had trusted the player with less |

Off switch: `MANTELLA_LW_TOUCH_CONSENT=0` (the actions are not offered and the game side is off).
## Personality profiles (adult women)

Individual, persistent profiles for adult women: desire, confidence, initiation, selectiveness, privacy, romance,
ease with closeness, faithfulness, pace, what draws and repels her, and her boundaries. Modes are manual,
automatic and hybrid, and hand-set values always win. Profiles change slowly with what happens to her, on the save
timeline. The player discovers them through trust: private, suspected, known, or a disclosed boundary. Romance and
consent read the profile, and desire is never a yes. Settings file: `data/livingworld/personality.json`. Admin
tool: `python -m livingworld.personality`. Migration 017. Off with `MANTELLA_LW_PERSONALITY=0`. Full details:
`livingworld/personality/README.md`.

## Identity guard (false name claims)

Two guards can stand in one conversation and both reach the dialogue model as "Whiterun Guard". If one then
introduces himself with the name of another actor in the conversation ("I'm Kolbeinn" from the guard who is
really Brand), `guard/identity_guard.py` refuses the claim: the line teaches nobody a name (fog and guard names
skip it), the model gets a one-line correction with the player's next line, and the attempt is stored in
`identity_conflict` (migration 018) and logged as `Living World identity: ...`. Who an NPC is never changes: the
`npc` row is keyed by the game's reference ID. Each named guard's prompt also lists the other named guards here.
Only self-introductions count ("I'm", "my name is", "call me"); talking about someone never does. No switch of
its own: it runs with the Living World and with guard names on.

## Squads (temporary walking party)

`squad/` tracks the player's walking party. The player asks in conversation ("Brand, come with me", "everyone,
follow me", "will you walk with me?"); an NPC joins only when their own reply says yes ("Aye, lead the way"), and
a no sends them back. Several can join, each as their own person (`npc_id`); nobody is in two squads; children
are never asked; the party is capped at 6. "Stand down" / "you're dismissed" ends it (name someone to dismiss
only them). Formation is set by saying so: loose ("spread out", "give me some room"), close ("stay close"),
autonomous ("use your own judgment", "scout ahead"), patrol ("keep patrol formation"). Each member's prompt says
they are in the player's party, with whom, and in which formation; asked NPCs are told to answer yes or no.

What it does not do: nobody is put in a follower faction, and no AI package or combat behaviour is changed, so
vanilla combat and routines are untouched. Members are held by Mantella's own conversation hold, which lasts only
while the conversation is open, so the squad ends (status `dropped`, reason `conversation ended`) when it ends.
The formation is recorded and told to the NPCs; it does not yet change how they walk (that needs game-side work).
Tables: `squad`, `squad_member` (migration 019). Developer view: `squad.service.report(db)`.
Off with `MANTELLA_LW_SQUAD=0`.

### In-game checks for squads and the identity guard (not covered by unit tests)

1. Talk to three guards, ask each by name to come along: each answers; those who say yes follow, those who say
   no do not. Look for `Living World squad: npc N joined` / `declined` in the Mantella log.
2. Say "stand down": the log shows who left; the guards stop following.
3. Say "stay close", then "spread out": the log shows the formation change; check whether anything visible changes
   (expected: not yet).
4. End the conversation mid-patrol: members become `dropped`; note whether the guards stop following.
5. Introduce guards one by one and watch for `Living World identity:` warnings. A guard giving another guard's
   name should be followed by a correction, and the name must not appear over the other guard's head.

## Party command: a companion speaks for the player (`dialogue/party.py`)

Hand the talking to a follower in the conversation: "Lydia, take over", "Mjoll, speak for me", "Grelka, question
him", "Lydia, ask Hulda about the dragon", "Handle this, Lydia". Take it back with "I'll handle this", "let me
talk", "I'll take it from here", "that's enough, Lydia". The companion must be addressed by name (her name opens or
closes the line); "don't speak for me" and "tell me about..." do nothing.

While she holds the floor, each group turn runs her first and the person she is talking to second (the person the
player named, else whoever spoke last). Each still gets their own AI call with only their own prompt, memories and
view of the talk: she is told she speaks for the player, in her own voice, and to say so when she does not know
something; the other is told she speaks for the player, who is still present. After the command they go on for
`MANTELLA_LW_PARTY_ROUNDS` exchanges (default 2, 0 = wait for the player every time) without the player, then the
mic opens; the player can still speak over them. A line from the player to the other person lets the player speak
for themselves that turn; a line to her ("Lydia, and the price?") sends her on again. Everyone present hears the
hand-over ("Torvar asks Lydia to speak to Hulda for them") as a shared note, so it is in each one's summary. Lines
are stored under whoever said them, in their own voice and subtitle. Nothing is stored about the floor: a new
conversation or a loaded save starts with the player speaking.

Party members are adults the game marks as following the player (`mantella_lw_follower` custom actor value from
`MantellaConversation.buildActorSetting`: a teammate or in Mantella's follow faction, never a child) or, with older
game scripts, active members of the player's squad. A follower nearby but not in the conversation (the game's
nearby scan carries a `follower` flag) is called over with Mantella's own AddToConversation action on the next line.

While the player speaks for themselves, followers no longer answer questions meant for someone else: an unnamed
line goes to the person the player is dealing with. A follower may add one short remark at most once every
`MANTELLA_LW_PARTY_INTERJECT` player lines (default 4, 0 = only when named); a "..." (nothing to add) is dropped
before it reaches the game. Never more than 2 speakers a turn.

Group talk also now shows each speaker only the messages they were present for (Mantella's join / leave log, as
the summaries already did), plus the exchange that called them over: someone who joins halfway no longer knows
what was said before they came.

Off with `MANTELLA_LW_PARTY_COMMAND=0`.

### In-game checks for the party command

1. With Lydia following, talk to Hulda (cast on both). Say "Lydia, ask her about rooms": Lydia speaks in her own
   voice and subtitle, Hulda answers her, twice more, then the mic opens. Log: `Living World party: Lydia speaks for`.
2. Say "I'll handle this" then ask Hulda something: Hulda answers you, Lydia stays quiet unless named.
3. Talk to Hulda alone with Lydia nearby, say "Lydia, speak for me": "Adding Lydia to conversation..." shows and she
   takes over once she joins.

## Shared fights (what each NPC remembers of a fight beside the player)

`combat/` turns the `fight` records the game already sends (one per adult who fought beside the player, when the
player's fight ends, with the lowest share of health they fell to) into a single `combat.fight` world event and
a separate first-person memory for each NPC. Two people in one fight remember it differently: who stood beside
them, and how badly they got hurt ("I came out of it without a scratch" / "I was nearly killed; it was close").
An NPC who was in the player's squad remembers being out on patrol with them. The player keeps their own memories.

Only a fight the player took part in, beside at least one NPC, is stored. Children are left out. The same fight
sent twice (an older save loaded) is stored once. The existing fight log and guard-duty handling of each record is
unchanged. Off with `MANTELLA_LW_COMBAT=0`. No migration: it uses `world_event`, `event_witness` and `memory`.

What it does not know, and so never says: who the enemies were, how many, who won, or who died (a dead actor sends
no record, so a friendly casualty is invisible today). The event's payload says `foes` and `outcome` are unknown.
For ambush, casualty and enemy-type memories the game would have to send more in the fight record (for example
the kinds and number of hostiles, the dead on each side, and whether a hostile appeared after the player stopped
fighting). That is a game-side change not made here.

Relationships: see "Fight bonds" below.

### In-game checks for shared fights

1. Take two or three guards (see Squads) into a fight and win it. Afterwards, in the Mantella log look for
   `Living World: stored fight event ...` listing everyone with their lowest health.
2. Talk to each guard later: each should be able to recall the fight, from their own side (the one who nearly died
   says so). Memories should not name enemies or claim a victory.
3. Fight alone: nothing should be stored. Fight with a guard who is not in a squad: the guard remembers it, without
   the patrol wording.

## Spatial and assignment context (field reports)

`spatial/` sets each shared fight (see Shared fights) against the assignment every squad member had at the time
(a guard duty: where it points, who gave it). Each fight leaves one `field_report` per member with an assignment
(migration 020), classed by place name only: `assigned` (at a place the duty named), `open_road` (open country, for
road work), `wilds` (open country, duty not about the road) or `elsewhere` (any other named place). There is no
map geometry, so nothing says "near" or "far".

The next time the player talks to whoever gave the assignment, that NPC gets one note per place. At the assigned
place the note says it is the place they meant, and that whether the trouble is dealt with is for the party to say.
Elsewhere it says this was not the place, not to treat it as the job done or as the trouble they heard about, and
to ask what was found. Task state, quest objectives and merit are never changed here; the existing duty rules
decide completion. Reports are told once. Off with `MANTELLA_LW_SPATIAL=0`.

Not done: rumours, unverified scout reports and "investigation completed" as data of their own, and finds that
are not fights (bodies, camps). The game sends no record for those; they need a game-side change.

### In-game checks for field reports

1. Get a bandit duty from a guard officer (for example a camp raid). Take a squad into a fight at a different
   named place. Check the log for the fight event, then talk to the officer: they should say it was not the place
   they sent you to, and not count it as done.
2. Fight at the assigned place, then talk to the officer: they should accept that it is the right place without
   claiming the bandits are dead.
3. Talk to the officer again: no repeat note. Talk to a guard who did not give the duty: no note.

## Fight bonds (relationships from shared fights)

`combat/bonds.py`: when a shared fight is stored, every participant's view of every other participant (the player
included, both directions) moves a little: familiarity +0.04, trust +0.03, respect +0.02, affinity +0.02. Staying
in the fight down to under half health earns the others +0.02 more respect. Each earlier fight between the same two
people shrinks the next by 1 / (1 + 0.5 n), so a campaign builds a bond and no single fight makes best friends.
It is only ever positive: the game does not say who fled, who struck whom or who died, so nothing can claim a
betrayal or grudge. Written as `relationship_change` rows (reason "fought side by side") caused by the fight's event
and memory, so it rolls back with saves and feeds `v_relationship`, reputation "regard" and formation behaviour.
The same fight sent twice changes nothing more. Off with `MANTELLA_LW_BONDS=0`. No migration.

Not done: negative changes (needs the game to report fleeing, friendly fire, casualties), and reputation spreading
by word of mouth from a fight (the existing gossip layer is untouched).

### In-game checks for fight bonds

1. Fight with a guard, then talk to them: they should treat you a little more familiarly. Do it again several
   times: each fight should matter less. Nothing should turn hostile from a fight alone.
2. Look in the log for `fought side by side` rows, or ask for the relationship in the debug tools.

## Conversational continuity (shared history and place memories)

The existing recall (`memory/recall.py`) already chooses each NPC's memories by importance and recency and keeps
what was said apart from what was seen. `continuity/` adds two small things on top, without putting the world
database in the prompt:

- **History with the people here.** For each person in the conversation (the player included) that this NPC has
  fought beside before, one line in the NPC's prompt: how many times, when last, near where. At most four people.
  It says the NPC knows only that they fought, not who the enemies were or how it ended, unless a memory says so.
  This is how a guard recognises a patrol companion even when that fight is not among the memories picked.
- **Place memories.** When the player's line names a place on the game's map, each NPC present gets, for that
  turn only, up to two of their own memories of that place that the prompt does not already hold (matched on the
  memory's location or its text). A memory is raised once per conversation. This is how "that road to Rorikstead we
  talked about" comes back.

Only the NPC's own participation and memories are read, so nobody can mention a fight they were not in. The
player's name is hidden from NPCs who do not know it yet (fog of war), as in the rest of the prompt. Off with
`MANTELLA_LW_CONTINUITY=0`. No migration, no extra AI call.

Not done: promises ("come back with stories") rely on the existing extraction having stored them as memories; this
step does not extract anything new. Quest and rumour context is as in "Spatial and assignment context".

### In-game checks for continuity

1. Fight beside a guard (see Squads), end the conversation, talk to them again later with another NPC present.
   The Mantella log's prompt for the guard should hold "I have fought beside <you> once...". Another NPC who was not
   there should have no such line about you.
2. Tell an NPC about a named place (for example a village on the map), then later say its name again. They should
   bring up what they remember of it, once.
3. Ask a guard who the enemies were in a shared fight: they should say they do not know, not invent it.

### Picking a conversation back up after a save load

A save made mid-conversation holds Mantella's conversation quest still running. When it loads, the game ends that
conversation (an end request) and, with the Mantella-Spell side of this change, starts it again a few seconds later
with the same people, if they are still within 15 m, alive, loaded and not fighting, and the player is not
fighting or already talking to someone else. The server (`continuity/resume.py`):

- **Closes the old conversation at its own time, not the save's.** The end request a load sends carries the
  loaded save's game time. That used to stamp everything said after the save (its memories, its Mantella summary)
  as if it came before it, so the loaded game remembered it. A load end (the game's `mantella_lw_load_end` flag, or
  an end time earlier than the conversation's own) now keeps the conversation's latest time.
- **Shows the NPC the talk in progress.** The start reply carries `mantella_lw_conv_id`, which the game keeps in the
  save and sends back on the restart as `mantella_lw_resume_conv`. The NPC's prompt then holds the last 12 lines
  of that conversation the loaded save may see (up to the save), framed as an interrupted talk: carry on, do not
  greet again. Lines said after the save are never shown.
- **Remembers it once.** If the old conversation ended after the save, its memories are not visible from the
  loaded save, so its lines up to the save are copied into the new conversation (`conversation_resume`,
  migration 023) and extracted once with it. If nothing was said after the save, the old conversation's memories
  are already visible: nothing is copied, the lines are only shown. People in the new conversation who were not
  in the old one join after the copied lines, so they do not "remember" them.
- **Refuses anything that does not clearly belong**: an id this save never reached, a conversation without the
  player or without anyone present now, or one whose last visible line is more than six game hours old. Those
  start fresh, as before.

Also fixed while here: the ordinary recap ("the last time I talked with...") showed lines said after the loaded
save; gossip claims and diary entries written by a background job that ran after a load landed on the new
timeline. All now follow the conversation's own timeline.

Not restored: the exact moment in the game (an NPC line half spoken, a pending action, a Mantella message thread);
the restart is a new conversation whose prompt carries the old one. Mantella's own summary of the old conversation
is not shown after the load when it ended after the save (the copied lines cover it). Off with
`MANTELLA_LW_RESUME=0` (the game then ends the conversation at a load, as before; the end-time fix stays).

#### In-game checks for picking a conversation back up

1. Talk to an NPC, ask something they answer, save mid-conversation, say something memorable, then load the save.
   "Conversation ended." then "Picking the conversation back up..." should show, and the NPC should carry on
   without greeting you and without knowing what you said after the save.
2. Same, but load the save straight after saving: still picked back up; the log says "its lines shown, not copied".
3. Load such a save, then cast the Mantella spell on someone else within a couple of seconds: no restart.

## AI cost logging: what each AI call costs

On unless you set `MANTELLA_LW_COST_LOG=0`. Every LLM call Mantella makes is recorded with its model, tokens and
cost: NPC replies (`dialogue`), the tool-calling model (`tools`), vision (`vision`), Mantella's conversation
summaries (`summary`), memory extraction (`extract`) and diaries (`diary`). `dialogue`, `tools` and `vision` are
the **foreground** lane (the player waits for them); the rest are **background**. With the Living World on
(`MANTELLA_LIVING_WORLD=1`) the records go to the world database's `llm_request` table: the row each NPC reply
already had now carries its tokens and cost, and every other call gets a row of its own (migration 024 added
`lane`, `cached_tokens`, `estimated` and `cost_source`).

Where the cost comes from (`cost_source`):

| Source | When |
| --- | --- |
| `reported` | OpenRouter said what it charged (the server asks for it with `usage: {include: true}`) |
| `free` / `local` | a `:free` model, or a model on this PC: $0 |
| `priced` | tokens times the price table in `perf/llm_usage.py`; add or correct prices with `set MANTELLA_LW_PRICES=C:\path\prices.json` holding `{"model id": [input $/M, output $/M]}` |
| `unknown` | none of the above: stored as $0, tokens kept, listed apart in the summary |

When a service sends no token counts (only OpenAI and OpenRouter are asked to; a local server could refuse the
extra field) they are counted locally with tiktoken and the row has `estimated = 1`. A reply cut off before its
end is still recorded.

**Summary:** `python -m livingworld.perf.costs "<save folder>\data\livingworld" --days 7` (or one world's
`.sqlite`). It opens the database read-only, so it is safe while playing, and prints the total, foreground against
background, by model, by task, by day, the NPCs whose replies cost most, and calls with no known price. It counts
every row whatever save it was made on: the money is spent either way. The server log also gets one line at the
end of each conversation: `Living World: conversation 41 AI cost $0.0031 (7 calls, 18240 tokens). AI cost this
session: ...`.

Code: `perf/llm_usage.py` (records, prices, ledger), `perf/costs.py` (summary), `integration.py`
(`record_dialogue_call`, `_store_usage`, `_run_job`). Upstream patches (marked `LIVINGWORLD PATCH: AI cost
logging`): `src/llm/client_base.py` (records every call; asks OpenAI/OpenRouter for usage),
`src/llm/function_client.py` and `src/llm/image_client.py` (their task names), `src/remember/summaries.py`
(summary calls named `summary`).

## Turn timing: where the wait between exchanges goes

On unless you set `MANTELLA_LW_TURN_TIMING=0` (works with or without `MANTELLA_LIVING_WORLD=1`). For every player
turn the server logs one line when the first line of the reply reaches the game, with the time between each step
it passed through:

```
Living World turn timing (Fralia Gray-Mane, mic): mic open to speech 2.31 s | speech to pause 3.10 s |
pause to transcript 0.62 s | transcript to AI request 0.004 s | AI request to first token 0.81 s |
first token to first sentence 0.40 s | first sentence to voiced 0.55 s | voiced to game 0.02 s |
wait after speaking 2.41 s
```

"pause" is the moment the mic's silence threshold passed (or push-to-talk was released), so "wait after speaking"
is what the player sits through once they stop talking, minus the silence threshold itself. Typed lines start at
"transcript". Steps that did not happen in a turn are left out (a goodbye line needs no AI call). The last 50 turns
are kept in `livingworld.perf.turn_timeline.TURN.finished`. Each mark is one clock read under a lock (under a
microsecond in tests); nothing here changes what the server or the game does.

Why it exists: the context the AI needs (identity, memories, relationships, gossip, world state) is built once per
conversation, and in group talk once per speaker in about 7 ms, so preparing it in the background would save at
most a few milliseconds of a 5 to 8 second wait. This log shows which of the other steps to work on.

Upstream patches (one line each, marked `LIVINGWORLD PATCH: turn timing`): `src/stt/stt.py` (speech heard, pause
reached), `src/conversation/conversation.py` (turn start, words known), `src/output_manager.py` (AI request, first
token, first sentence, first voice line), `src/game_manager.py` (first line handed to the game, conversation end).

## Background context preparation (group talk)

On unless you set `MANTELLA_LW_CONTEXT_PREP=0`. In group talk each speaker's prompt is rebuilt on every turn. When
the mic opens for the player's line, one background thread reads each NPC's recalled rows (`recall_for`: facts,
memories, recap, gossip, opinion of the player, beliefs about who is present) and keeps them by NPC. When the
turn's prompt is built, `recall_text` uses that copy only if the world, timeline, conversation, NPC, player,
everyone present and the game time all match and nothing that recall reads was written since; otherwise it reads
fresh as before. Writes are seen through a SQLite trace callback on the store's connection; the tables recall
reads are worked out from the schema (views expanded) and checked by tests against what SQLite reports as read.
Lines and participant rows of the current conversation, new events, tasks, AI call records and similar writes
do not count. The background read writes nothing; rehearsal counts are added at hand-over as before. One-to-one
talk does not use it (its prompt is built once per conversation). The worker and the write watch stop when the
conversation ends. Code: `livingworld/dialogue/context_prep.py`; hooks: `LivingWorld.player_turn_started` (from
`Conversation.process_player_input` when the mic opens), `_prepared_recall` in `recall_text`, and
`cancel_context_prep` (from `GameStateManager.end_conversation`).

Measured on a copy of a real save (two NPCs, ten turns, cloud sandbox): 9 to 10 of 10 turns used the prepared copy,
the background read took about 1.3 ms per NPC, the write watch cost about 2 us per statement (about 0.5 ms per turn),
and the prompt build went from 6.6 ms to 5.8 ms per speaker. The saving is small because the prompt was already
cheap; this is mainly the safe hand-over shape a later NPC context cache can use.

## Context growth benchmark

`python -m livingworld.perf.context_bench` measures how the cost of building NPC context grows with a world's
history, before any NPC context cache is built. It never runs in the server and changes no behaviour. It builds
throw-away synthetic worlds whose scale 1 matches a real 12-game-day save (memories, facts, gossip, relationship
changes, conversations, save-reload timelines per day), then times `recall_for` and each of its parts and counts
statements. `--db PATH` also measures a copy of a real world (the original file is only copied, never opened);
`--full-prompt` also times `recall_text` (every Living World block in the prompt) in a headless group talk, the
way group talk rebuilds it for each speaker on each turn. `--out` writes JSON.

Measured 2026-11-16 (cloud sandbox, three NPCs with the player):

| History | recall_for per NPC | recall_text, one group speaker |
|---|---|---|
| real save copy (12 days) | 1.3 to 1.6 ms | not measured |
| x1 (12 days) | 2.2 to 2.4 ms | 7 ms |
| x10 (~4 months) | 5.6 to 5.9 ms | 25 ms |
| x50 (~1.6 years) | 24 to 26 ms | 96 ms |
| x200 (~6.5 years) | 92 to 97 ms | about 7 s (hygiene catch-up, below; removed since) |

What grows: every timeline-scoped view re-walks the active save's chain of reloads (about two a day of play), and
`v_relationship` re-adds all relationship changes on each read. After a long jump in game time, hygiene catch-up
(since removed with the dirt system; was `hygiene/model.py`: `next_bath_due` calls `state`, which re-reads every hygiene change, every quarter day) cost
1.6 s at x50 and did not settle at x200.

## Mic capture layer (`livingworld/audio/`, `MANTELLA_LW_AUDIO_V2=1`)

Off by default. When on, `src/stt/stt.py` takes its microphone audio from `AudioCapture` instead of opening its own 16 kHz stream, so the same microphone signal can feed two paths on one sample clock:

- **Analysis path**: native rate (48 kHz for the Steam Streaming Microphone), DC removal and one fixed gain from the mic profile. Nothing else touches it.
- **Speech-to-text path**: the same signal resampled to 16 kHz, then only the filters the mic profile lists (none by default), then a soft limiter that acts above 0.9 of full scale. It reaches Mantella's existing speech detector and Moonshine/Whisper as 512-sample blocks, exactly the shape they got before.

The device, fixed gain and filters come from the active profile in `Documents\My Games\Mantella\data\audio\mic_profiles.json`, which the calibration page (`python -m tools.voice_lab`, `/calibrate`) writes. `MANTELLA_LW_AUDIO_DEVICE=<name>` captures a different input by name. No profile: the Windows default mic at 0 dB with no filters, a warning in the log, and the analysis signal marked as unverified. If the capture layer can't open the device, Mantella falls back to its own stream.

**Handoff.** `livingworld.audio.handoff.subscribe(fn)` calls `fn(UtteranceAudio)` for each finished player utterance, on a separate thread, before speech-to-text runs. An `UtteranceAudio` carries an id, wall-clock start and end, both audio arrays (analysis at native rate, speech-to-text at 16 kHz), the capture-clock sample range, the speech detector's probability per 32 ms block, the capture mode (`vad`, `proactive` or `ptt`), whether the listen timeout ended it, the pause threshold used, a `transcript` future, whether an NPC voice line overlapped (`None` until the first NPC line), and a mic snapshot (device, gain, noise floor, SNR, clipped samples, `analysis_clean`). Proactive mode gives one final utterance per turn. Typed lines give none. Consumers should copy and enqueue; nothing is written to disk and the arrays are dropped when the last consumer returns. With no subscribers nothing is copied.

Also in this change, whatever the flag: the saved mic WAV and the Whisper upload clamp samples before the int16 conversion instead of wrapping.


## The cutpurse inquiry, and a few fixes from the 2026-11-17 play log

* **Theft inquiry** (`guard/inquiry.py`, `need: "inquiry"` on `market_theft`): no longer solved by any conversation in
  Whiterun. When it opens, two market folk (not the complainant or suspect) are picked as witnesses, each with a clue
  (they remember it, `event_witness` 'saw', and tell the guard sent to it; the complainant names them). Each one
  talked to is a task change `asked: <name>`. An off-screen culprit went to ground at a hideout (Warmaiden's, The
  Drunken Huntsman, Belethor's General Goods, Arcadia's Cauldron): after asking at least one person, a conversation
  there is `tracked: <place>` and the people there see the thief cornered. A named suspect must be arrested (G2f).
  Reporting before that, after asking around, is "not ready" (no reprimand); with nothing done it is still a false
  report. The complainant is never also the suspect. Incidents opened before keep `need: "seen"`.
  "debug guard seen" solves an inquiry.
* **Wrong camp**: reporting a bandit duty done after fighting somewhere else (a named place, not the open road) is
  `wrong_place`: no reprimand, the duty stays open and the superior says it was the wrong place.
* **Dismissed / discharged**: for 30 days the guard (`S.ended`) knows it; the one who dismissed the player says so
  plainly and hands out no shifts; the uniform line no longer says they do not know the player.
* **"debug ..." lines** (`dialogue/debug_lines.py`): the command still runs, but the NPC is shown a neutral stand-in,
  and the line stays out of the conversation log (memories, facts, leads, diaries), task/lead/squad hooks and
  Mantella's summary. Off with `MANTELLA_LW_HIDE_DEBUG=0`.
* **Misheard test commands** (`debug_lines.command_text`): speech recognition's "The Bug Guard Reinstate" or
  "Debug guard re-in-state" is read as "debug guard reinstate". Misheard "debug" ("the bug", "de bug", "debugg",
  "d bug"...) counts only when the next word starts a command family (guard, face, profile, max, clean, filthy)
  and the whole line parses as a known command; split or hyphenated command words are closed up only into known
  command words. The server log says "heard '...' as the test command '...'". Off with `MANTELLA_LW_DEBUG_FUZZY=0`.
* Heard-from-the-teller lines swap the name the sentence actually starts with for "they" ("theypped by" fixed);
  arrests and cleared camps no longer name the superior as the object ("arrested me Mikael"); everyday words that
  open a sentence ("Things", "Everything") are not leads; yes/no fact values are dropped and the extraction prompt
  says whose detail a fact is ("Hoda, the barkeeper" is Hoda's job).
* `livingworld.*` loggers now reach Mantella's console and logging.log (the audio v2 "capturing" line, trips,
  touch, squad and others were silently dropped).

## Tone of voice: the tone wheel, judged against the live voice (`livingworld/voice/tone.py`, `live.py`)

The player picks the tone they mean on the **tone wheel** (LWToneWheel.esp in Mantella-Spell: eight lesser powers
`Tone: Friendly / Polite / Flirty / Stern / Threatening / Sarcastic / Pleading / Neutral` for the Spell Wheel).
The pick reaches the server as its own request (`mantella_lw_tone_set`, with the player's Speech skill), answered
at once outside the conversation lock, because it arrives while a player input request waits for speech.

Each spoken line is then measured from the capture layer's `UtteranceAudio` (needs `MANTELLA_LW_AUDIO_V2=1`) on a
worker thread: loudness, pitch median and range, longest pause / voiced share (hesitation) and speaking rate from
the transcript. Values are turned into z-scores against a **rolling in-game baseline** (the last 60 lines on this
mic, saved as numbers in `data/audio/baseline/<mic>.ingame.json`), so loudness only ever counts relative to the
player's recent lines: the Steam Link mic has a noise gate, and Voice Lab ran at another gain. Until 6 lines are
in, the Voice Lab baseline stands in for the level-free measures only. Measures Voice Lab validation marked
`dropped` for this player (spectral tilt, acoustic rate) are not used. No audio is kept.

z-scores become plain cues (louder / quieter / shouting / whisper, higher / lower pitch, lively / flat, hesitant,
rushed / slow, steady). The cues are scored against the picked tone (`FIT` table; Speech skill forgives small
slips, up to +0.8 at 100) into convincing / fits / unreadable / unconvincing / clashes, and the NPCs get a note:
"[Tone of voice] Zachary is trying to sound threatening. How it came across: hesitant, with long pauses, pitch
higher than usual. The voice works against it: it falters: it sounds like a bluff." The HUD shows
`[Tone] Threatening: clashes (hesitant, higher pitch)` with the `[Mic]` line (same reply keys, also when the
speech HUD is off). With no tone picked, a striking delivery (shouting, whispering, faltering) still gets a short
note. Typed lines with a tone picked: the NPCs go by the words. The pick ends with the conversation (a pick made
before talking waits up to ten minutes). Delivery never feeds consent.

Switches: `MANTELLA_LW_TONE=0` (all off), `MANTELLA_LW_TONE_HUD=0`, `MANTELLA_LW_TONE_UNPICKED=0`.

## Territorial lordship L1: the Plains Wardens' charter (`livingworld/lordship/`, `livingworld/civic/`)

Design doc 2026-11-20 (milestones L0-L7). **Off unless `MANTELLA_LW_LORDSHIP=1`.** Test commands follow
`MANTELLA_LW_LORDSHIP_DEBUG` (on with lordship unless `0`).

* **L0 civic core** (migration 027): `institution` (the Jarl's court, the Plains Wardens) and an append-only paper
  `ledger_entry` (a balance is the sum of its entries; a transfer is two rows sharing a `transfer_key`). Never
  touches gold in the player's inventory. Both on the save timeline.
* **L1 the charter** (migration 028): `charter` (versioned terms, district, powers per `data/charter_terms.json`
  level 1-5), `charter_change` (active, under review, suspended...), `compliance` (one row per term per 30-day
  month), `influence_snapshot` (the seven measures, power, legitimacy, gap and band) and `official_stance`
  (Balgruuf, Proventus, Irileth from `data/court.json`: weights for compliance, restraint, thrift, the Jarl's
  standing and their own regard, shifted by `trusting`/`greedy` traits).
* **Monthly reckoning** (`reckoning.py`, rules only): judge personnel cap, patrols and reports; pay the stipend
  and allowance in full, half or not at all; take wages and feed; recompute measures; update stances; at most one
  official move (Proventus withholds the next payment, Irileth urges a review, Balgruuf suspends, restores,
  confirms or commends); missed terms cost the Jarl's trust. Caught up at conversation start, at most 24 months
  per conversation. No outcome is scripted: `python -m livingworld.lordship.dev scenario all` shows loyal service,
  overreach (review, then suspension), neglect (payments withheld) and reconciliation (charter restored).
* **What the game can see.** A term is excused until the game says it counts that kind of fact
  (`lordship.watching`) or one is reported. In L1 nothing in game reports yet (the L2 bridge reads the cavalry
  mod), so in play the charter only exists through test commands.
* **Prompts.** Balgruuf, Proventus and Irileth get the charter, last month's reckoning, their view with reasons
  and any recent move. They may argue but agree no new terms (negotiation by words is L2).

Test commands in conversation: `debug charter grant [level N]`, `debug charter watch`, `debug charter riders N`,
`debug charter horses N`, `debug charter patrol [N]`, `debug charter report`, `debug charter month` (run the next
reckoning now), `debug charter status`. Results go to the server log.

In-game check (needs the game): with `MANTELLA_LW_LORDSHIP=1`, talk to Balgruuf, say `debug charter grant`, then
`debug charter riders 20` and `debug charter month` twice; Proventus and Irileth should then speak of the
Wardens growing past their charter, and Balgruuf of a review or suspension.

## Diplomacy: a memory of the war talks, not a script (`livingworld/diplomacy/`)

Design doc 2026-11-24 ("Living World diplomacy: audit and design"). **Off unless `MANTELLA_LW_DIPLOMACY=1`.** Test
commands follow `MANTELLA_LW_DIPLOMACY_DEBUG` (on with diplomacy unless `0`). With the flag off every prompt,
including the extraction prompt, is unchanged.

The rules remember what was said and work out who could know it; they never decide an outcome. Nothing moves an
NPC toward agreeing: the dialogue model voices each leader from their convictions, history and interests.

* **No new AI calls.** After a political conversation (a figure from `data/figures.json` took part, or the
  transcript mentions the war, a leader, the Thalmor, the Concordat, a truce, an alliance or a meeting), one
  participant's normal memory extraction (the NPC who heard the most lines) also returns a `diplomacy` list.
* **Checked against the transcript** (`record.py`): the line must exist and be said by the named speaker; a
  question stays a question, "if/unless" makes it conditional, "what if/suppose" hypothetical, hearsay a rumour;
  only a person can commit themselves (anything said on someone else's behalf is a report).
* **Migration 030** (new tables only, all on the save timeline, statuses as append-only change logs):
  `political_position` (per person, per dimension: empire, stormcloaks, thalmor, negotiation, concordat, ceasefire,
  alliance; layer personal or official), `dip_statement`, `dip_awareness` (said / witnessed / told / courier /
  rumour), `dip_commitment` (+ change), `dip_meeting` (+ change), `dip_invitation` (+ change), `dip_attendance`,
  `dip_followup` (couriers).
* **Positions.** Figures are seeded at game time 0 the first time they are met (lore-based, every dimension on its
  own: disliking the Thalmor says nothing about the Concordat). Afterwards only the person's own asserted words
  move them: private words the personal layer, public words a faction head's official layer. Public words never
  rewrite private belief.
* **Promises** open / kept / withdrawn / lapsed (due date passed) / broken (missed an accepted meeting). Kept and
  broken move only `reliability` standing of the person promised; trust is never moved by these rules.
* **Meetings.** An invitation is only delivered when the invitee is told (in person, by whoever carries it, or by
  courier); only the invitee's own words answer it (accepted, conditional, declined, countered); agreed when every
  invitee accepted; convened only when two or more expected parties are at the venue together in the game;
  concluded when that conversation ends, with attendance written and absentees' promises broken. An answer that
  mentions a courier/letter reaches an absent inviter after 2 game days.
* **Gossip.** A first-hand public statement becomes a `declared` claim (no opinion change by itself) held by those
  present; court circles (`windhelm_court`, `solitude_court`, `whiterun_court`, `thalmor_embassy`) are gossip
  communities of the figures Living World has met; whoever hears it that way holds the statement as a rumour.
* **Double-dealing.** Someone who comes to know the same person took opposite stances on one issue in two
  conversations within 30 days loses a little `honesty` standing for them (once per pair).
* **Prompt block** ("The war and the Thalmor: what X knows of the talks") for figures and anyone holding a
  statement: convictions (private), the official line if different, what they said (private or in front of
  others), promises, invitations to them, what they heard (marked unconfirmed). It ends by saying these are
  records, not instructions, and that they may agree, set conditions, refuse or change the subject.

Journal (read-only, safe while playing): `python -m livingworld.diplomacy.journal --db "<save>\data\livingworld\<World>.sqlite"`
shows only what the player has learned (confirmed versus report/rumour, conditions, promises, meetings,
unresolved issues); `--gm` shows everything, including private convictions. In conversation: `debug diplomacy
status`, `debug diplomacy journal`, `debug diplomacy catch up` (results in the server log).

Limits: nothing moves NPCs to a venue (an NPC who agrees may use Mantella's own Follow); a change of mind within
30 days can read as double-dealing; lines spoken before the scribe joined a group are not read; the extraction
model can still mislabel a line (the journal shows the quote).

In-game check (needs the game): with `MANTELLA_LW_DIPLOMACY=1`, ask Ulfric in private whether he would consider a
truce, end the conversation, run the journal; then talk to Tullius and confirm he does not know what Ulfric said.

## Territory: who holds the camps, as the game saw it (`livingworld/territory/`)

**Off unless `MANTELLA_LW_TERRITORY=1`** (debug commands follow `MANTELLA_LW_TERRITORY_DEBUG`). The game (LWTerritory)
owns the map, timers and every soldier; Living World only mirrors it and never moves soldiers or changes owners.
- Records `type=territory` arrive in `mantella_lw_events`. Site vias: occupied, reinforced, cleared, withdrawn,
  established, contested, abandoned, sighted. Garrison vias: assign, recall, dead, replace, transfer.
- Migration 031: append-only `territory_change` (previous owner, new owner, date, strength, contested, cooldown),
  `garrison_assignment`/`garrison_status`, and `territory_knowledge` (witnessed / reported / told / rumor, with
  confidence). Timeline-scoped, so an older save rolls it back.
- NPCs are not omniscient: only people within 50 m with line of sight, or the commander and officers, know a
  change; others hear it by thin, seeded gossip (confidence 0.4-0.5, once per person). Children are excluded.
- Events are `territory.<kind>` world events. Prompts get a short block only when the person knows something.
- Sites: `territory/data/sites.json` (the 8 Whiterun camps). Test: "debug territory status|occupy|reinforce|clear|establish|tell [site]".

## Memory integrity (Dec 1 Riften audit, migration 032)

Memories should say what happened, opinions should follow evidence, and agreements should hold until someone says
otherwise. Nothing here makes NPCs more agreeable; it makes them accurate.

- **Contact intent** (`perception/contact.py`, off `MANTELLA_LW_CONTACT_INTENT=0`): a player hit carries what the game
  saw (health before/after, weapon drawn, source, power/sneak/bash, follower, whether the victim turned on the
  player, streak). Classified intentional / ambiguous / accidental / collision / defensive. Only intentional hits
  become attacks, gossip and standing; an ambiguous one leaves a small "couldn't tell whether it was meant" memory
  (once a day); a harmless follower bump leaves nothing. Old records without the fields stay ambiguous.
- **Reclassify tool** (`python -m livingworld.perception.reclassify`): dry run by default; `--list` shows hits,
  `<event_id> <intent> --note "..." --apply` hides the memories, knowledge and standing it caused (never deleted),
  `--undo <id> --apply` restores them. Run on the live DB only with the user's say-so.
- **Provenance** (`memory/provenance.py`, off `MANTELLA_LW_PROVENANCE=0`): something the NPC heard in person is not
  stored or recalled as hearsay; a report of something said in the same conversation is rejected; a companion
  (follower or squad) hears a conversation from its start even when Mantella adds them late.
- **Common knowledge** (`social/data/riften.json`, off `MANTELLA_LW_COMMON_KNOWLEDGE=0`): what Mjoll and Aerin know
  about Riften, the Flagon and the Guild, seeded once per save.
- **Mission commitments** (`social/commitments.py`, off `MANTELLA_LW_COMMITMENTS=0`): agreed / objection / proposal /
  accepted / rejected / withdrawn / done, from the extraction call already made, each on the line that said it.
  The NPC may object, propose or pull out, but changing the objective means saying so and asking.
- **Routine companion orders** (`memory/routine.py`, off `MANTELLA_LW_ROUTINE_FILTER=0`): follow / wait / dismiss /
  mount / gear / formation orders are state, not memories, filtered before writing; a memory repeating a recent one
  is skipped. Weighty exchanges (refusals on principle, coming along into danger, dismissal after betrayal) stay.
- **Evidence rule** (`social/evidence.py`, off `MANTELLA_LW_EVIDENCE_RULE=0`): one event moves a standing by at most
  0.25; a strong opinion needs two distinct events; a bystander not close to the victim records the hit without
  "X is quick to violence".
- **Undercover** (off `MANTELLA_LW_UNDERCOVER=0`): a follower or squad member knows a borrowed uniform is a disguise
  and keeps the cover; strangers' prompts no longer say the truth at all.

In-game checks (need the game): bump Lydia with a sheathed hand (no memory, no "punched" line); punch a stranger for
real (attack memory as before); have Mjoll agree to scout the Ratway, then ask her later what she agreed to.
## Speech normalization and intent (`livingworld/speech/`)

Between the speech-to-text transcript and the AI prompt, a light layer with no extra AI call (about 1-20 ms a
line; the name catalogue loads once, ~0.1 s):

- **Correction from context.** Misheard Skyrim names, places and terms are corrected using who is in the
  conversation, names said in the last few lines, the player's leads, the guard duty in hand, the location, worn
  items and spells, and a catalogue of every named NPC (Mantella's `skyrim_characters.csv`), map-marker places,
  holds, factions and titles. "Lidia" -> "Lydia" (in the scene), "Devlin Malory" -> "Delvin Mallory" (catalogue),
  "Fall Creek" / "Dawn Star" -> "Falkreath" / "Dawnstar", plus the known mishearings in `dialogue/hearing.py` and
  `speech/lexicon.py`. A real English word is never rewritten into a name ("solitude", "mortal", "vault", "hold"
  stay as said; a very close one is only noted, as before). Grammar, homophones, slang and profanity are untouched.
- **Raw and normalized kept apart.** Only corrections at confidence 0.8 or more change what the NPC hears; 0.55
  to 0.8 become a "may be" note (the hearing note does this for known mishearings). The raw transcript is never
  overwritten: the [Mic] HUD, the player's subtitle and voice line keep it, and every line goes to the speech
  audit log, `data/livingworld/speech/<world>.jsonl` beside the world database (raw, normalized, each correction
  with confidence, reason and the context that supported it, STT quality and why, the context used, the intent,
  the verdict, held actions, wall clock and game time; rolled over at 5 MB). Read it with
  `python -m livingworld.speech.audit "<path>.jsonl" --last 20 --changed`. The Mantella transcript and the
  Living World conversation log store what the NPC heard.
- **STT quality.** Local Whisper's own `avg_logprob` / `no_speech_prob` for the utterance (`src/stt/stt.py`), plus
  text signs: many words that are neither English nor a known name, a word stuck on repeat, noise markers, broken
  fragments. Typed lines count as clear. Tiers: high (0.8+), moderate (0.5+), low.
- **Intent.** Orders become a small representation: "Have Lydia establish a perimeter around the entrance" ->
  target Lydia, action perimeter (set a guard around it and watch every way in), location the entrance, objective
  (none get in or out unseen). Several orders and several NPCs in one line work ("Lydia, hold the bridge while
  Faendal scouts ahead", "Lydia and Faendal, guard the gate", "Everyone, fall back"), as do "have / tell X to",
  polite requests ("could you guard the door?") and pronouns that fit one person. Modern words (perimeter,
  reconnaissance, logistics, chain of command, intelligence gathering, checkpoint, defensive formation, supply
  distribution, negotiation, evacuation, overwatch...) are understood, never rejected. Nothing here makes anything
  happen in the game: the NPC gets a short note of what is asked, and the AI decides as before.
- **Lore-appropriate replies.** A standing prompt rule (block "Words <player> uses") says to understand odd words
  but always answer in the plain speech of Skyrim. When the player uses one, the note gives its meaning and how
  well each NPC follows it, from their bio and name: soldiers and housecarls know tactics, thieves know watching and
  word-gathering, merchants and innkeepers know supplies and bargains, scholars follow it in a learned way, common
  folk get the gist or ask.
- **Ambiguity safeguards.** Questions and remarks are always answered. An order is held when the line came
  through badly, its target is unclear (an unknown name, "her" with two women present, no name among several
  people), it rests on a doubtful correction, it is said mockingly ("oh great, attack the Jarl, brilliant idea"),
  or a confusable word changes its meaning ("stay him" / "slay him", and on an unclear line "let him go" / "let
  him know", "seal it" / "steal it"). Then the NPC is told not to act and to ask the player, in character, what
  they meant, and consequential tool calls (attack, follow, travel, give, release...) are dropped for that reply
  (log: `Living World speech: held 1 action(s) until the player's order is clear`). The next line clears it.

Switches (all on by default with the Living World): `MANTELLA_LW_SPEECH=0` turns the whole layer off;
`MANTELLA_LW_SPEECH_REWRITE=0` notes corrections but the NPC hears the raw words; `MANTELLA_LW_SPEECH_INTENT=0`
drops the intent and vocabulary notes and prompt rule; `MANTELLA_LW_SPEECH_CLARIFY=0` drops the clarification
hold; `MANTELLA_LW_SPEECH_AUDIT=0` stops the audit file.

### In-game checks for speech normalization

1. With Lydia following, say "Lidia, wait here" (or any slightly off name): the Mantella log shows
   `Living World speech: heard 'Lidia, wait here' as 'Lydia, wait here'`; the [Mic] HUD still shows the raw words.
2. Say "Lydia, establish a perimeter around the entrance": she answers in her own words (a watch on the approaches,
   not "perimeter"). Say the same to an innkeeper: they get the gist or ask what you mean.
3. With two women in the conversation, say "Tell her to attack the bandits": the NPC asks who you mean; nobody
   attacks. Log: `Living World speech: asking the player to clarify`.
4. Afterwards open the audit file (`python -m livingworld.speech.audit ... --changed`) and check raw vs
   normalized lines read right.

## Evidence and investigations (`livingworld/evidence/`, migration 033)

What an investigation can show is decided by rules, never by a model. Design: Claude Doc TNTkKs9uLTTpaSHB4Dm3JQ.

- **Matters.** A matter is one alleged offence (`law/data/offenses.json`: theft, bribery, intimidation, abuse of
  authority, murder, complicity), each with four elements, one per facet: event, identity, intent, responsibility.
  States: UNVERIFIED, UNDER_INVESTIGATION, SUBSTANTIATED, INSUFFICIENT_EVIDENCE; the legal layer (law/, migration
  034) alone writes FORMALLY_CHARGED, ESTABLISHED_BY_AUTHORITY and DISMISSED, through `review.set_status` with its
  case step as the cause. Everything is append-only and on the save timeline: loading an older save hides later
  statements.
- **Exhibits.** What someone said or handed over, classed from where it came from (rumour, allegation, firsthand,
  secondhand, physical, documentary, financial, official record). Its root decides independence: a witness is their
  own root; something heard is traced up the chain of custody to the first person who held it, so ten people
  repeating one rumour are one source. A document, ledger entry or record is its own root.
- **Support per element.** Each exhibit's weight is capped by its class, by whether its class can carry that facet,
  by an item the game never saw (0.2), an unknown root (0.1), a conflict of interest (x0.75, in its direction:
  the suspect denying, family defending, the complainant accusing) and impeachment (x0.5). The strongest per root
  counts, and roots combine as independent. Intent without words is capped below "supported" unless two roots show
  it. Thresholds in `evidence/data/standards.json`.
- **Finite by construction.** An investigation's objectives are fixed when it opens (the elements then missing),
  with a 14-day budget, extended once by 7 days only if something new came in during its last 3. A closed matter
  reopens only for a new root bearing on a missing element, at most twice. Overdue matters are reviewed at the next
  conversation start.
- **In conversation.** When an NPC is a party to a matter and its investigator is present, that NPC's extraction
  call (no extra AI call) also returns their statements about it; when the NPC runs it and the player is present,
  the player's statements too. A serving guard also takes complaints, which open a matter (and, from sergeant up,
  start the investigation). Lines and speakers are checked as for reports. Investigators get a prompt block of what
  is supported, what is missing and who has not been heard; witnesses remember what they said.
- **Arrests.** A matter in the guard's hold adds to arrest evidence only as far as it identifies the suspect.
- **E0 fixes.** A rumour heard again from another teller now copies the teller's claim (chain of custody) and moves
  the listener once, not once per retelling. The Riften seed's "Maven's money and the bought guard" is a conviction:
  "I am convinced, though I have never proved it, that ...".

Developer CLI (server stopped): `python -m livingworld.evidence.dev --db <world>.sqlite list | show N | open ... |
investigate N --by player | party N witness "Grelka" | review N | catch-up`.

Switch: `MANTELLA_LW_EVIDENCE=0` turns the layer off (statements, complaints, prompt block, reviews, the arrest
bridge and the E0 custody rules). Migration 033 still runs.

### In-game checks for investigations

1. Open a matter with the CLI (`open murder "Deaths at the docks" --jurisdiction "The Rift" --investigator player`
   and `party 1 witness "Grelka"`), then ask Grelka in game what she saw. The log shows
   `Living World evidence: Grelka: 1 statement(s)`; `show 1` lists her exhibit and the support per element.
2. Have someone report a theft to an NPC guard sergeant while you are there: a matter opens (`list`). Complaints
   made to the player are not read (the player has no extraction call).
3. Hear the same rumour from two people: `who_knows` shows one claim with a chain, not two.

## Plains Wardens detachments, phase 1: the Riften Undercover Watch (`livingworld/wardens/`)

Design doc: https://claude.ai/artifact/6YQwSqDFkZqA6KCFUkAFKH. OFF unless `MANTELLA_LW_WARDENS=1` (test commands off
with `MANTELLA_LW_WARDENS_DEBUG=0`). Migration 035 (`035_wardens_core.sql`).

* **Detachments** come from `wardens/data/detachments.json` (first: Riften, commander Grelka, six posts with the
  brief's staffing: Marketplace 2, canal and docks 2, Mistveil Keep 1, Bee and Barb 1, Ratway entrance 1, city
  gate 1). Counts are data; `deploy N` takes any count up to the 12 actors LWRiftenWatch.esp provides.
* **Roster** = the territory garrison roster (`garrison_assignment`, site key `det:riften`, faction `wardens`), so a
  person holds one posting anywhere. The commander is the posting with rank `commander`.
* **Shifts** (`patrol_shift`): a post with staff 2 is kept day and night, staff 1 keeps the post's day hours. The
  start-conversation reply sends every plugin actor's post and hours (`mantella_lw_wardens_shifts`); the plugin
  keeps time between conversations.
* **Cover identities** (`cover_identity`, `cover_knowledge`): each undercover Warden passes as a Riften city guard.
  Fellow Wardens, the commander and the player know the truth (origin assigned / commander / player); anyone else
  only through a recorded way (told, deduced, witnessed, exposed).
* **Prompts**: a Warden gets both identities, post, shift (on or off duty now), colleagues, and who in the room must
  be kept in the dark; the commander gets the roster; a person who knows a present Warden's secret is reminded of
  it; everyone else gets nothing from here (the Riften uniform attitudes still apply, which is the cover working).
* **Phase 2, the commander's command** (`wardens/command.py`, `words.py`, `orders.py`): every outcome is a
  `command_decision` row with its authority level and reason. The authority table (`wardens/data/authority.json`,
  the brief's Part III) says what a commander does alone, under conditions, or only with the player's word. Spoken
  orders to a commander who is in the conversation: "take command of the Riften detachment" (deploys it under the
  person addressed), "put Haldor on the gate" (refused with a reason and an alternative if the Warden is unfit, the
  post unknown, or it would leave a post unguarded; "I insist" overrides the last), "raid the Ratway" (Grelka's
  doctrine objects unless the player insists; never with fewer than 4 fit Wardens; recorded as planned, nothing is
  carried out before phase 4), "you have my permission" / "request denied" (answers the latest pending request).
  Once per conversation each commander covers any post left with nobody fit for duty with a spare from a doubled
  post. The commander's prompt lists her authority, the last decisions (within a day) and pending requests.

Test commands (said or typed in a conversation): `debug wardens status | deploy [N] | appoint | shift <name> <post>
[start end] | tell <name> | recall`. Developer tool: `python -m livingworld.wardens.dev plan [--count N]`,
`python -m livingworld.wardens.dev --db "<world>.sqlite" status` (opens the save read-only, no migration).

Not built yet (later phases): quest templates (LWWardensOps.esp). Incidents with provenance, the offscreen tick,
couriers and reports moved to the shared intelligence layer (`livingworld/intel/`, below; user decision 2026-12-03). Game side: `Tools/LWRiftenWatch` in Mantella-Spell (spec only until
built on the PC).

## Autonomous information exchange (`livingworld/intel/`, prototype I0-I4)

Plan doc: https://claude.ai/artifact/P1t7ZCkBS1H3Row14MVtZ1. **Off unless `MANTELLA_LW_INTEL=1`** (test commands off
with `MANTELLA_LW_INTEL_DEBUG=0`). Migrations 037 (items, verification, routes, deliveries, ticks) and 038
(directives, reports; `v_known_facts` now leaves network copies out of plain recall). Rules decide everything; the
only AI is the normal reply of the person the player talks to.

* **Networks and seats** (`intel/data/networks/riften.json`): who sits where, whom they report to and brief on which
  topics, their clearance (public < internal < restricted < secret) and compartments. Riften, as confirmed by the
  user 2026-12-03: Zachary central, Maul Captain (the Rift's `guard_captain` office), Indaryn merchant intelligence,
  Drifa civilian intelligence, Melaran covert handler, Grelka the Wardens, the Riften Wardens undercover, Laila civil
  administration (the `jarl` office), Ulfric political oversight (remote: couriers take 2 days). Holders are found by
  placed reference ID then name; a seat stays vacant until the world has met its holder. `seats.appoint` moves a seat
  in play (`office_term` key `net.riften.<seat>`). The first tick records Maul's pardon and appoints him Captain.
* **Items** (`intel_item`): one assertion, its topic, classification, place and original source (`root_key`). Each
  person's copy is their own `knowledge` row (`intel_id`), with teller and parent copy. Provenance levels: firsthand,
  testimony, secondhand, rumour, suspicion. Status: unverified, supported, corroborated (two independent roots, one of
  them known), verified (only on a game record, a firsthand report or a substantiated matter; never by simulation),
  refuted, misleading. Independence is the evidence layer's root rule, so repeated rumours never climb.
* **The tick** (`intel/tick.py`): at conversation start, each completed 6-hour period since the last one is worked
  once (at most 14 days): arrivals handed over, new knowledge of seat holders taken in (claims and witnessed events
  on the network's topics only), offscreen orders worked, new intelligence weighed for orders, things passed on (at
  most 3 per holder per period, never to someone not cleared, a distrusted colleague is not briefed), daily reports
  written at 18:00.
* **Authority** (`intel/data/authority.json`): A acts alone (observe, interview), B when the item meets its condition
  (search, deploy: corroborated; detain: verified), C only with the player (political arrests, covert operations,
  martial law, talks). Any action on a protected person or place (the Black-Briars, Mistveil Keep, the Jarl, Ulfric)
  is C. Offscreen work only reveals what the game or an admin scenario recorded; a detention stays assigned until the
  game or the player confirms it.
* **Reports** (`intel/reports.py`): words on the record, delivered when the author next speaks to the player alone;
  only then does the player hold the items. With others present the author offers to report in private. Asking "any
  news?" / "latest intelligence" gets the reported items; "you have my permission (order N)" / "denied" answers an
  order waiting for the player.

Test commands: `debug intel status | seed | tick | report | away | approve N | deny N | done N | scenario warehouse |
tell <words>`. Journal of a database copy: `python -m livingworld.intel.dev "<copy>.sqlite" [riften] [--tick GT]`
(`--tick` writes: never on the live file while the game or Mantella runs). Game day N is taken as game_days N-1 to N
(the scenario fact "day 94, 23:00" is game_days 93.96).

In game (flag on, Riften): `debug intel scenario warehouse`, then let Drifa see or hear of trouble near the Black-Briar
warehouse; wait a day; Maul should offer his report when you speak to him alone, and Drifa should ask your leave to
watch the warehouse.

## Law: the legal code, offices and what people know of it (J1, `livingworld/law/`)

Phase J1 of the legal system (design doc https://claude.ai/artifact/Qt2sHKnsL4PN6GMaCxpNKi). **Off unless
`MANTELLA_LW_LAW=1`.** Rules hold the law; the AI only voices what a person would know of it. Cases, charges,
hearings and verdicts come in J2 to J5, on top of the evidence layer (`livingworld/evidence`).

- **The code** (`law/data/offenses.json`): 29 offenses in the eleven categories (assault and murder, theft and
  burglary, fraud and extortion, bribery and corruption, abuse of authority, unlawful detention, intimidation and
  coercion, conspiracy, obstruction, organised crime, treason and military). Each has elements, each with one facet
  the evidence layer weighs (event, identity, intent, responsibility), a severity S1 to S5 that sets the forum
  (magistrate or hold court; military offenses go to a tribunal), defenses and penalty ranges. No offense carries
  death. The evidence layer reads the same file.
- **Codes and holds** (`law/data/codes/`): the Lex Imperii in Imperial holds; the Stormcloak code (the same without
  the Concordat's Talos ban) in Stormcloak holds, using the sides in `guard/data/uniforms.json`. Hold edicts add or
  remove offenses (the Rift adds smuggling). `law.code.in_force(db, hold, gt)` resolves it for a deed on one day.
- **Changes in play** (`law_change`, migration 034): `enact`, `amend`, `repeal` and `set_allegiance` (a hold changing
  sides). They apply from their effective day on, never backwards, and roll back with an older save.
- **Offices** (`law/data/offices.json`, `office_term`): Jarl, steward, housecarl, magistrate, judge, captain and reeve
  for the Rift and Whiterun, with their powers. Lore NPCs by form ID; off-screen named holders where Skyrim has none
  (all editable in the JSON). `offices.appoint` (Maven made Jarl after an Imperial victory, a replacement magistrate)
  and `offices.set_status` (suspended, removed, resigned, restored) write rows on the save timeline. A suspended or
  removed holder no longer exercises the office.
- **Legal knowledge by role** (`law/literacy.py`, `law/data/literacy.json`): resident, trade, enforcement (guards,
  housecarls, the captain) and legal (Jarl, steward, magistrate, judge, reeve). When the player's last words touch the
  law (arrest, evidence, rights, trade, corruption, punishment, Talos), the NPC's prompt gets at most two lines: the law
  in force in the hold, and that topic at their tier. A resident is told they do not know the finer points, so the AI
  does not invent procedure. Children get nothing.

Dev tool (read-only; never writes to a world): `python -m livingworld.law.dev validate | code --hold "The Rift" |
offense bribery | bench --hold Whiterun [--db World.sqlite] | lines --hold "The Rift" --say "..." [--tier 0..3]`.

In game (Riften, flag on): ask a guard "can you arrest someone for bribery?" and a farmer the same question. The guard
should explain warrants and the two-day hearing; the farmer should know only that a guard needs a reason, and say so.

## World grounding: real places, invented ones kept as claims (migration 036)

The Beanery (Dec 1, Riften Ratway): asked where people talk, Dirge said "Try the Beanery ... look for a pair of
Nords there". No such place exists. Nothing in his prompt named Riften's real taverns, so the dialogue model filled
the gap; Mjoll repeated it, and Mantella's summary kept "the Beanery" as a Riften tavern for every later prompt.

- **Gazetteer** (`grounding/gazetteer.py`): the places that exist. Hand-checked vanilla towns and named buildings
  (`grounding/data/places_vanilla.json`, inns/shops/guild halls with their town), every vanilla map marker,
  territory sites, and `places_installed.json`: every named location, interior cell and map marker in the active
  load order, mods included, made by `python -m livingworld.grounding.extract_places "<Data>" "<plugins.txt>" <out>`
  (read-only). The server re-scans in the background when `plugins.txt` is newer than the file
  (`grounding/refresh.py`, off `MANTELLA_LW_PLACES_SCAN=0`); the file lives next to the world databases.
- **Prompt** (`grounding/prompt.py`): a short "Places" block: the named buildings of the town the conversation is in
  (from the game's location name: "The Ragged Flagon" -> Riften), the other towns of the hold, and one rule: name a
  real place or describe it plainly; a deliberate lie that suits the character is still allowed. ~15 names.
- **Checker** (`grounding/detect.py`): every NPC line is read for capitalised names in a place position ("try the
  Beanery", "at Haldor's Alehouse"). Real -> nothing happens. A misheard real place ("Haunting Brew Metery") -> a
  note gives its real name. Unknown -> a **claim** (`place_claim`): who said it, where, which line, who heard it,
  and the first time anyone said it (a repeat by Mjoll points at Dirge's). People, gods, factions, races, months and
  generic words ("the Stables", "the Riften Council") are not places. Lowercase descriptions always pass.
- **Next turn**: the speaker is told privately there is no such place (a liar may stand by the story, an honest
  speaker should not send anyone there again, here are the real ones); every other NPC present is told privately
  they have only the speaker's word for it.
- **What lasts**: new Mantella summaries are told which names were claims and then checked; the first mention reads
  "a place Dirge called 'the Beanery' (nobody has found such a place)". Older summary files (the Dec 1 ones) are
  read the same way without touching the files: a one-time scan of older NPC lines records their claims
  (`place_claim_scan`). Extraction memories and gossip reports get the same wording; the speaker's own extraction
  says whether they made it up on purpose (`intent` lie/story/joke/sincere; a lie reads "a place I made up").
- Nothing ever turns a claim into a place: it is not in the gazetteer, gets no map marker, and `exists_in_game`
  becomes 1 only if a later scan of the installed game finds the name (a mod added it).
- **Misheard names, put right out loud** (`grounding/correction.py`): when you say a place the game does not have,
  an in-game line asks `[Place] Did you mean Valtheim Keep? If "Balltime Keep" is wrong, say "I meant Valtheim Keep".`
  (or, with no likely match, to say "I meant" and spell it). Corrections the player can say: "I didn't mean Balltime
  Keep, I meant V-A-L-T-H-E-I-M Keep", "You heard me wrong. V A L T H E I M", "That's not what I said, I said
  Valtheim Keep", "No, Honningbrew: H O N N I N G B R E W" (letter names like "vee ay el" work too). Right after the
  prompt a bare spelling is enough. The correction is kept (`place_correction`, on this timeline), this
  conversation's stored lines are rewritten (`utterance_correction`, source player_confirmed, raw text kept), every
  NPC present is told the right name, the misheard name is never kept as anyone's invented place, and summaries read
  the real name. The prompt is shown with the `[Mic]` lines (same keys, no Papyrus change).
- **People and ordinary words are never places** (fix 2026-12-03). Before it, summaries read "Jarl a place Anuriel
  called 'Laila Law-Giver' (nobody has found such a place)" and "a place Jarl Ulfric Stormcloak called 'the way'":
  unmet characters were not known as people, "the Way of the Voice" was cut to "the Way", and the rewrite matched
  "the way" in lowercase. Now every character in `data/Skyrim/skyrim_characters.csv` (with or without a title)
  is a person, single ordinary words (`detect.COMMON_WORDS`) are not place names, a claimed name is only matched
  with its capital, and old wrong claim rows are skipped by every reader (no DB edit needed). Text already written
  is put back when read (`claims.unannotate`); to fix the stored text itself:
  `python -m livingworld.grounding.repair summaries <conversations\<world>> --out <empty folder>` (writes repaired
  copies, originals untouched) and `python -m livingworld.grounding.repair db <copy.sqlite> [--apply]`.

Off: `MANTELLA_LW_GROUNDING=0` (no prompt block, no checks, no rewriting). Timing (tests): ~0.05 ms per NPC line,
~0.2 ms per prompt block, ~11 ms to build the gazetteer once per process; real corpus 0.32 ms per multi-sentence
reply.

### In-game checks for grounding

1. In the Ragged Flagon, ask Dirge where people who talk can be found: he names the Bee and Barb, the Flagon or
   "the tavern by the market", not a new name. The prompt log shows `Places, for Dirge:` with Riften's places.
2. If an NPC still invents a place, the Mantella log shows `Living World grounding: <NPC> named '<name>', which
   the game does not have`; on your next line the NPC corrects or stands by it, and a companion doubts it.
3. Talk to Mjoll again: her summary memory reads "a place Dirge called 'the Beanery' (nobody has found such a place)".
4. Say a place badly on purpose ("Take me to Balltime Keep"): the `[Place] Did you mean ...` line shows. Answer
   "You heard me wrong, V A L T H E I M": `[Place] Corrected: Valtheim Keep` shows, the log says `the player
   corrected 'Balltime Keep' to Valtheim Keep`, and the NPC uses the right name.

## Dragonsreach governance: the Steward's Desk (G1, `livingworld/governance/`, migration 040)

Audit and MVP doc: https://claude.ai/artifact/YNSq5kUpAXTqjBHXD2NsLo (approved 2026-12-06). **Off unless
`MANTELLA_LW_GOVERNANCE=1`** (test commands off with `MANTELLA_LW_GOVERNANCE_DEBUG=0`). Migration 040 adds new tables
only (petitions, decisions, consequences, assignments, ledger tags, weekly standing, notices); nothing existing changes.
Rules decide every number; the only AI is the normal reply of whoever the player talks to, told what the ledger says.

* **The post**: Clerk of the Court (`court_clerk` in `law/data/offices.json`; off-screen holders Hrolfdir Quill-Hand in
  Whiterun, Saldis Ink-Finger in the Rift until the player takes it). Offered once the player has met Proventus and the
  Jarl's regard is at least 0.2: tell Proventus "I accept the post", then say yes. He hands over the Court Ledger.
* **The treasury** is a civic purse (`civic/ledger`): opening 6000 gold, weekly hold tax and gate tariffs in, guard
  wages and upkeep out (`governance/data/governance.json`). Every court entry carries a `gov_ledger_tag` (category +
  line). Transfers always balance.
* **Petitions** reach the steward's desk from the world: a bandit or Thalmor camp near the farms, a treasury short of
  two weeks' wages, two or more guard incidents in a week, thefts, a Plains Wardens month reckoned, the fortnight's
  repairs; at most 4 a week, one per cause (dedupe key). Each has 2-3 options with costs and effects.
* **Authority**: the clerk decides options up to the limit (200 gold, 400 after two commended weeks). Over the limit,
  or money to the player's own company, only the Jarl may grant: refer it ("put petition N to the Jarl"), he rules by
  the day's end on the treasury and his regard. A petition nobody decides lapses to the steward's default, and the
  steward and the Jarl think less of the clerk. Every decision asks the player to confirm with a spoken yes or no.
* **Consequences** are scheduled rows applied exactly once: regard of officials and petitioners, the townsfolk's
  regard, news, follow-up petitions, guard assignments (Caius's men ride a patrol, success seeded by day and cause).
* **Weekly review** (`review.py`): Proventus's and the Jarl's regard, petitions handled on time, the reserve, the
  townsfolk, and how the Jarl's and townsfolk's regard moved that week. Bands commended / sound / doubtful / failing;
  failing brings a warning, failing again within 21 days a suspension; the Jarl restores the clerk after 14 days
  once his regard is back at 0.3. Proventus and Caius write weekly reports, given once when next spoken to.
* **The clock**: court days are worked at conversation start and when the ledger is opened (at most 30 days per
  call; after a longer absence the older days are skipped). Loading an older save branches like everything else; a
  crash mid catch-up resumes after the last day written.
* **The Court Ledger** (`ledger_book.py`): the game sends `mantella_lw_gov_ledger` (world id, game days, section)
  outside any conversation; the reply lists short pages (treasury, petitions, standing, reports, news). Game side:
  `Tools/LWStewardLedger` in Mantella-Spell.

Test commands: `debug court status | appoint | petition [kind] | decide N [option] | refer N [option] | day | week |
suspend | restore | ledger | check`. Without the game: `python -m livingworld.governance.dev scenario [name]` plays
careful / reckless / absent / miser / no_clerk courts for 8 weeks and checks the ledger; `python -m
livingworld.governance.dev status|check|ledger "<copy>.sqlite"` reads a database copy (read-only).

In game (flag on): talk to Proventus, "I accept the post", yes; "what petitions are waiting?"; "decide petition 1,
patch it", yes; open the Court Ledger; wait a week (`debug court week`) and talk to Proventus for his report.

## The courier network: autonomous letters and summons (`livingworld/courier/`, migration 043)

People decide on their own to write to the player, and the vanilla courier carries the letter (game side:
Mantella-Spell `Tools/LWCourier`, `LWCourier.esp`). Design and audit: https://claude.ai/artifact/2DCCBcZnpLRFFJEfFZXg5t.
**OFF unless `MANTELLA_LW_COURIER=1`** (test commands off with `MANTELLA_LW_COURIER_DEBUG=0`). No AI calls.

* **Reasons, never a number alone** (`occasions.py`): a public political move reaching a figure who knows the player
  (news travels 1.5 days between courts), advice the player gave a figure that later events touch (revisited, or
  challenged when the figure never agreed), `territory.*` news (Thalmor moves; a Wardens-held camp falling is
  critical for anyone who saw it), a pending diplomatic invitation to the player, an intel/court report its author
  could not hand over, a commitment gone quiet for 5 days, a court warning (the Jarl summons), and a close friend
  (affinity and familiarity 0.35+) not seen for 21 days.
* **Judgement** (`decide.py`): reason weight + relationship fit + stage + character (pride, patience, duty, warmth,
  reserve; figures in `data/courier.json`, everyone else from traits) + correspondence record (answered, ignored,
  declined, counsel given) + a stable hash. Threshold 0.55. A proud sender ignored twice will not ask for counsel
  again until the player answers; dutiful commanders keep sending dispatches. Every decision (sent, held, cooldown,
  suppressed) is in `courier_decision` with its factors.
* **Flood control:** per-sender cooldown by urgency (7/3/1/0 days), the same topic within 5 days, one non-urgent
  letter per 2 days overall, at most 3 waiting. Critical letters and owed ones (invitations, reports) skip the
  overall limits.
* **Delivery** (`delivery.py`): ready after travel time (urgency and holds crossed), one Sealed Letter in the vanilla
  courier's satchel carries every letter in flight, receipt delivers them all, a stuck letter is retried and lost
  after 3 tries, an undelivered letter expires. Delivering an invitation advances `dip_invitation`; delivering a
  report writes `report_delivery`, so the author will not repeat it in person.
* **Answers** (`outcomes.py`): come, ask for a later meeting, decline, write back (agree / urge caution / disagree /
  ask for more facts), or set aside. No answer by the deadline is "ignored"; accepting and never coming is
  "missed". Each writes the sender a memory and a trait-shaped relationship change (max 0.05 per dimension).
  Talking to the sender while their summons is open settles it ("met") and gives them, in their prompt only, the
  private reason the letter never showed.
* Requests: one type `mantella_lw_courier`, step in `mantella_lw_courier_op` (poll, dispatched, received, read,
  answer). Conversation start sends `mantella_lw_courier_on` so the plugin learns the world and port.
* Test: `debug courier write counsel` (also royal, military, invitation, warning, emergency, private, personal),
  `debug courier status`, `debug courier tick`. Report: `python -m livingworld.courier.report --db <World>.sqlite`.

## Autonomous NPC social scenes (`livingworld/social/scenes/`, slice S1)

Plan doc: https://claude.ai/artifact/1uzNQCPqoLCtYb7uLwihcQ. **Off unless `MANTELLA_LW_SOCIAL=1`.** Migration 042
(`social_scene`, `social_scene_member`, at most one open scene per timeline, view `v_social_pair_last`). Game side:
Mantella-Spell `MantellaConversation.psc` (`LivingWorldSceneStepBack`).

* **Start:** in a talk with two NPCs, the player says "I'll leave you two to talk" (or "talk amongst yourselves", "I'll
  step back", "you two should get acquainted"). The NPCs answer in a few words; the player-talk reply then carries
  `mantella_lw_scene_step_back` and the game takes the player out. Mantella goes radiant; the scene opens. More NPCs
  than `MANTELLA_LW_SOCIAL_MAX_PARTICIPANTS` (2 for now) or a child present: refused.
* **Turns:** each line is its own AI call through GroupTurn, with the speaker's own prompt (bio, memories, their own
  view of the others from `v_relationship`), never the upstream radiant prompt that holds everyone's bios. Who speaks
  is decided by rules (`scoring.py`, no AI call): initiative from traits, mood, relationship, being addressed, the
  subject, fairness, a seeded chance, times engagement. Below 0.3 nobody speaks; two silent rounds end the scene.
* **Tags** (cut before the voice, like the mood tag): `<scene pass>`, `<scene topic WORDS>`, `<scene leave REASON>`
  (then a parting line and Mantella's remove-character action).
* **End:** line cap (`MANTELLA_LW_SOCIAL_MAX_LINES`, 16), time cap (`_MAX_DURATION`, 360 s), quiet, someone left, a
  save load (`reload`), the flag switched off, the conversation closing. Casting Mantella on one of them brings the
  player back in and suspends the scene; stepping back again resumes it.
* **Memory:** per-NPC extraction as usual, on the scene's own timeline. For scene members it also asks for
  impressions of the others, each tied to a line the person said or heard; written as `relationship_change` with
  reason `social_scene conv N`, at most 0.08 per dimension, once per conversation. Talking together alone changes
  nothing.
* **Records:** `world_event` `social.scene_start/suspend/resume/leave/end`; with `MANTELLA_LW_SOCIAL_DEBUG=1`
  every speaker choice is logged with its scores and written to `decision_trace`. Pair cooldown
  (`MANTELLA_LW_SOCIAL_COOLDOWN`, 24 game hours) is read by `manager.cooldown_ok` for NPC-started scenes (S3).

In game (flag on): talk to Gerdur and Hod together, say "I'll leave you two to talk", step away. They should talk a
few lines each and stop by themselves; casting on Gerdur brings you back in.

## The Whiterun Crisis: Embassy Fallout (`livingworld/crisis/`, `livingworld/tactics/`, migration 045, Milestone 1)

Design: https://claude.ai/artifact/HoxtUL8WY6LJHNbkKadK7Z. OFF unless `MANTELLA_LW_CRISIS=1`; test commands follow
`MANTELLA_LW_CRISIS_DEBUG` (on with the crisis unless 0); companion capture follows
`MANTELLA_LW_CRISIS_COMPANION_CAPTURE` (on unless 0; chance in `crisis/data/crisis.json`). Server only so far: the
game plugin (`LWCrisis.esp`: envoys, camp, patrols, wagons, prisoners) is Milestone 2 onward.

- **Faction stances** (`faction_stance_change`, `v_faction_stance`): how the Thalmor, Empire, Stormcloaks, Whiterun and
  Plains Wardens regard each other and the player (regard, trust, respect, grievance), each change with a reason and
  an event. Person-level views stay in relationship/standing/political_position.
- **Crisis phase and pressure** (`crisis_change`, `v_crisis`): dormant, diplomatic, presence, hostilities, settled,
  ended. `director.catch_up` works each day once per conversation (at most 14): cooling, heat while Whiterun holds a
  Thalmor envoy or Elenwen, phase moves only with enough pressure, a minimum stay and a cause the player made; real
  fighting starts hostilities, terms settle it from any phase, low pressure steps it back.
- **Thalmor moves** (`crisis_move`, `v_crisis_move`): at most one planned move a day plus offers of talks in every
  phase. An assault is only planned if the field commander's doctrine likes the odds (`tactics`).
- **Captives** (`detainee`, `v_detainee`): always the original npc row; status, site, guards, failed rescues, follower
  state and open recovery routes. A row without a way back is refused (`detention.NoRoute`); a failed rescue moves the
  prisoner down the captor's chain; a companion is released by the captor after 10 days (5 after a failed rescue);
  `ensure_leads` gives a believable person (Irileth, the Jarl, family) a true lead after 2 days.
- **Memory**: everything is a `crisis.<kind>` world event with witnesses, first-person memories, relationship changes
  and spreadable claims in the existing tables; prompts (`crisis/prompts.py`) show a figure only their own side's line
  and prisoners, a captive their captivity, family a missing relative, a lead holder their lead.
- **The embassy** (`crisis/seed.py`, `crisis/data/embassy_seed.json`): `debug crisis seed [day N]` or
  `python -m livingworld.crisis.seed --world <db> [--at N] [--apply]` (dry run on a copy by default; verified backup
  before `--apply`). `python -m livingworld.crisis.recover --world <db> [--conversations <folder>]` reads what the
  playthrough remembers (read-only, immutable).
- **Tactics** (`livingworld/tactics`): perception (only what one observer can see), assessment (odds and confidence),
  decision (engage, detain, intimidate, negotiate, shadow, ambush, call reinforcements, retreat, avoid) from doctrine
  presets, commanders or a person's traits. Pure functions; `doctrine.wire` gives the six integers the game will read.

Test commands: `debug crisis status | seed [day N] | tick | moves | odds <preset> | negotiate | concede | refuse |
threaten | detain envoy | release envoy | detain elenwen | release elenwen | agree | killed thalmor | repelled |
capture <name> [companion] [at camp] | rescue <name> | fail <name> | release <name> | home <name>`.
Tests: `tests/livingworld/test_crisis.py`, `tests/livingworld/test_tactics.py`.

## Speaker attribution and conversational identity (`livingworld/dialogue/attribution.py`)

Every dialogue turn has an authoritative speaker taken from the record, never inferred: `UserMessage.speaker_id`
(`"player"` for the player's own words, `None` for stand-ins nobody said aloud), each `AssistantMessage` sentence's
`Character`, and the `utterance` rows written from them. Each message also carries `turn_id` and `created_at`.
Nothing infers a speaker from proximity, from names in the text, from the last NPC named or the last NPC to arrive.

Speaker, recipient and referenced people are kept apart. A name counts as the **recipient** only when it is used in
direct address ("Lydia, ...", "what do you think, Lydia?", "Lydia what do you think"); a name merely mentioned
("Lydia told me...", "ask Lydia", "Lydia's sword") is a **reference**. This decides who answers the player in a group,
who answers next after an NPC's reply, which NPC a social scene treats as spoken to, and which AddToConversation
calls the join filter keeps. `utterance.addressee_id` (in the schema since 001, never filled before) now records the
recipient. No migration.

What changed in the prompts:

* a one-on-one reply is generated for the one NPC in the conversation, not `last_added_character`;
* after other NPCs spoke and left, the remaining NPC's thread shows their lines as `Name: text` user lines and the
  player's lines with the player's name (`one_on_one_view`), instead of the others' lines as the NPC's own words;
  tool calls the reply makes still reach the real history;
* in group views the player's words always carry the player's name, so they never read as the previous NPC still
  talking, and own lines are found by speaker id (game ref id + name), not by name;
* an assistant message holding lines by two speakers is always labelled, whatever the conversation's size;
* conversation summaries label every line with its speaker;
* the nearby-NPC hint says those people are "not part of this conversation";
* the recap of the last talk marks "(me)" by speaker id, not by name.

An NPC line that credits a statement to the wrong person ("like you said, the bandits are at the mill" when Lydia said
it) gets a correction note for that NPC alone on the next turn, but only when the record shows who really said it.
A reference nobody here matches gets no note (it may come from an older conversation).

Known limit (upstream): Mantella's `Characters` is keyed by name, so two NPCs with the same name cannot both be in
one conversation (the second is taken as an update of the first).

Tests: `tests/livingworld/test_speaker_attribution.py` (the ten scenarios of the brief plus the pieces they rest on).

## Companion initiative: companions speak up on their own (`livingworld/initiative/`, migration 046)

Off unless `MANTELLA_LW_INITIATIVE=1`. Companions (the game's followers: teammates or Mantella's Follow) start
talking without being spoken to, about what they actually perceived or remember, in their own manner and at their
own pace. Game side: Mantella-Spell `Tools/LWInitiative/README.md` (no plugin; three scripts recompiled).

**How a remark happens.** While no conversation runs, the game polls every few seconds with what it measured: the
place (and the one before, and how long ago it changed), the weather class, the player's state, 16 of the game's
own counters (chests looted, items stolen, pockets picked, locks picked, kills by kind, quests and objectives done,
dungeons cleared, places discovered, murders, assaults, trespasses), up to 3 followers near the player (distance,
line of sight to the player, busy) and up to 8 people within 20 m (which followers can see each). The server finds
occasions, picks at most one speaker, and the game starts a one-on-one conversation in which that companion speaks
first. Their prompt holds a brief (`# <Name> speaks up`) with the facts and nothing else to go on.

**Occasions** (`occasions.py`), each with the facts it rests on and who could perceive it:

| category | when | who perceives it |
|---|---|---|
| arrival / departure | 6-150 s after a place change (a home city or a place visited before with the player is personal) | followers within 20 m |
| weather | rain or snow starting / stopping, outdoors | followers within 20 m |
| theft_seen, crime_seen, lockpick | the game's counter moved since the last poll | followers with line of sight to the player within 15 m (plus how many bystanders could see) |
| looting | 4+ containers in 5 minutes | followers within 20 m |
| after_fight | 5-60 s after combat ends, with the kill counts | followers within 20 m |
| quest_done, dungeon_cleared, discovery | the counter moved (quest names are never guessed) | followers within 20 m |
| known_face | a person the follower can see and knows (relationship row or a memory of their own) | that follower only |
| recall_words | a line the *player* said, in a conversation the follower was in, while they were there (0.08-3 game days ago) | that follower only |
| own_memory, grievance, objection | their own weighty memory about the player, a recent drop in how they see the player with their own memory of why, an objection to a plan never settled | that follower only |
| silence | nobody has spoken for longer than this follower tolerates (about 5 min restless, 25 min content) | followers within 20 m |

**Personality** (`traits.py`): initiative, verbosity, sarcasm, opinionated, curiosity, confidence, interruptibility,
challenge, silence tolerance, awareness, plus interests, home places and a style phrase. Built-in entries for
well-known companions (`data/companions.json`: Vex outspoken and cynical, Lydia reserved and dutiful, Serana
curious, Mjoll righteous, Cicero relentless ...); everyone else from their bio traits (`social/traits.py`) and bio
words, with a fixed per-person nudge. A hand-set file wins: `data/livingworld/initiative_traits.json` in the
Mantella folder or `MANTELLA_LW_INITIATIVE_TRAITS`, keyed by name or `Plugin|0x00xxxxxx`, e.g.
`{"Lydia": {"initiative": 0.6, "challenge": 0.5}}`.

**Throttling** (`schedule.py`): nobody speaks in combat, menus, swimming, sneaking, an intimate scene nearby, the
first 20 s after a load, the first 5 s after a doorway, or while a conversation runs; a drawn weapon allows only the
remark after a fight. A global gap (`MANTELLA_LW_INITIATIVE_GAP`, 90 s), a personal gap that grows for the reserved,
and a cooldown per category; something striking (interest >= 0.85, e.g. theft in front of them) halves the personal
and category waits. Among several followers the most relevant speaks, and whoever spoke last yields on an even claim.
`MANTELLA_LW_INITIATIVE_RATE` (0-3, default 1) scales everyone. A topic is never raised twice (timeline-aware).

**Answering or not.** A remark waits `MANTELLA_LW_INITIATIVE_SILENCE` (8 s) for the player to speak, a question
`MANTELLA_LW_INITIATIVE_QUESTION_WAIT` (20 s); silence ends the conversation quietly (mic input only). Answering makes
it an ordinary conversation. Each remark's life is stored: offered -> started -> spoken (the line) -> answered /
unanswered, or dropped when the game never started it (`v_initiative_remark`).

**Identity.** The opening stand-in ("Vex speaks up on their own. Zachary has not said anything to Vex.") carries no
speaker and is never stored as the player's line. Quoted player words come only from rows whose speaker is the
player, in conversations the companion took part in while present. The brief lists the companion's own recent lines
so they do not repeat themselves.

**Cutting into the player's talk with others.** With the switch on, the party command's follower remarks
(`MANTELLA_LW_PARTY_INTERJECT`) follow personality: each follower's own gap scales with initiative and
interruptibility, the one the subject concerns most speaks, and their note keeps who said what apart and lets a
challenging companion correct the other person by name.

`MANTELLA_LW_INITIATIVE_DEBUG=1` logs every decision and shows a notification naming the occasion.

**In-game check** (needs the game): with Vex (or any follower) along, walk into Riften and wait; steal something in
front of her and a guard; empty five chests in a dungeon; stand silent for ten minutes; then talk with a merchant
and see whether she cuts in. Check that she never comments on something she could not see, that an ignored remark
ends after a few seconds, and that answering carries on normally.

## Senses and knowledge boundaries (`perception/senses.py`, `knowing.py`, `overhear.py`)

What an NPC can see, hear and know is worked out in code from what the game measured; prompts only receive what
the code allowed. Off with `MANTELLA_LW_SENSES=0` (every part falls back to the old distance + line-of-sight test
and the old wording). No migration.

**What was already there (unchanged, reused):** witness range + line of sight for perceived events
(`formation.perceives`), the listening window for late joiners and "never downgrade" (`memory/provenance.py`),
knowledge origins witnessed/told/overheard/read/rumor/inferred on every `knowledge` row, private notes per NPC
(`dialogue/private_notes.py`), speaker attribution (`dialogue/attribution.py`), misheard speech-to-text
(`MANTELLA_LW_HEARING`, a different thing: the STT, not the NPC's ears).

**The shared sense gate** (`senses.py`). One place answers "could this person have perceived that?":

| sense | rule (metres) |
|---|---|
| sight | needs line of sight (the game's `HasLOS`: walls, doors, floors block it), within 20, awake. For an instant event (a blow, a grab) facing counts: within 60 degrees a clear look, to 110 the corner of the eye (confidence x0.6), further round nothing. A lasting state (someone standing undressed) ignores facing. |
| hearing | speech clear within 5, fragments within 10, voices without words within 18; through a wall or door each band is halved; loud sounds (a fight) carry twice as far; a sleeper hears only a loud sound close by. Personality moves hearing a little (x0.8-1.2): nosy, anxious, suspicious people catch more. |

The game's `HasLOS` does not clip an NPC's check to where they face, so the Spell fork now sends the facing angle
(`GetHeadingAngle`) and sleep (`GetSleepState() == 3`): on each witness as `had_los;angle;asleep` and on each nearby
actor as `los`, `angle`, `asleep`. Older builds send neither and the old rules apply.

**Events heard, not seen.** A blow that lands is loud: someone close by who could not see it (wall, back turned,
asleep) gets a memory of what they heard ("I heard what sounded like a scuffle close by ..., but I couldn't see what
happened or who it was"), `source_kind='heard'`, about nobody. They get no `event_witness` row, so no claim, no
gossip as a witness and no relationship change. Quiet events (grabs, drinks, thefts) leave the unseen with nothing.

**Overheard conversations.** People near a conversation but not in it now catch what the gate allows of each line,
from where the game says they stood that turn: the line word for word, fragments (words dropped in runs, gaps shown
as "...", fixed per line so nothing is re-rolled), or only that someone was talking. Without line of sight the
speaker is "someone". A bystander who joins later is shown exactly what they caught before joining (and told not to
fill the gaps); when the talk ends each bystander keeps one `heard` memory ending "That is all I heard of it."
Overhearing never writes `knowledge` or claims. Bystanders must already have a row (met before) and must be
reported with `los` by the game.

**Who is around.** Each NPC's prompt now says, per nearby person, whether they are in plain view and can hear, may
catch parts, are out of sight (and so cannot see the conversation), or are asleep, instead of one "also nearby"
list. A one-line rule tells the NPC to claim only what is listed and to say plainly when unsure.

**Source on every recalled line** (`knowing.py`). Memories carry "(..., I saw it myself)", "(..., I heard it but did
not see it)", "(..., someone told me; I did not see it)", "(..., my own guess, not something I know)". Facts fix two
old renderings: overheard/read rows no longer read "Hilde overheard that ..." (as if the teller had), and an
inferred fact is "I suspect, but do not know, that ..." instead of "I know ...". Overheard, read and rumour claims
are now recalled too, each worded by its route ("It is only a rumour").

**Companion initiative** uses the same gate for "seen" occasions and adds `crime_heard`: a companion who could not
see the player's assault or murder but was in earshot may remark on the noise, never on who did it.

### In-game checks for senses

1. Stand behind a closed door from Hilde while talking to Gerdur at normal distance: Gerdur's prompt (log) says Hilde
   is out of sight; after the talk Hilde has an "overheard" memory with "..." gaps, or none if too far.
2. Punch Hod with Sven facing away: Sven later says he heard a scuffle but did not see it.
3. Talk with Lydia while Vex stands ~8 m away in view, then add Vex: Vex knows fragments of what was said, no more.

## Bounty, arrest and lawful hostility, phase E1 (`livingworld/enforce/`, migration 047)

Server rules only: no Papyrus, plugin or game-file change, and the vanilla follower commands (dialogue and the VR
pointer) are untouched. Design: https://claude.ai/artifact/W67gsdkgbwb63WpDT7WYyf (revision 2 with the eight E1
amendments). **OFF unless `MANTELLA_LW_ENFORCE=1`.** No AI calls. Children are never part of it (Python refuses first,
triggers hold the line). Every row is on the save timeline.

* **Three judgements kept apart**: willingness (`conscience.py`, -1..1), belief (`belief.py`, justified / doubtful /
  wrong, about one action: attack, arrest or stopping a crime in progress) and the legal ruling (`legitimacy.py` +
  `force.py`: lawful / excessive / unlawful from authority, grounds, procedure, proportion). The player's bounty
  stays vanilla's.
* **Numbers** live in `enforce/data/rules.json`. Conscience: loyalty +0.45, grudge +0.30, allegiance +0.20, bond to
  the target -0.45, Morality restraint -0.30; bands are half-open (willing >= 0.40, torn 0 to < 0.40, unwilling < 0).
  Scores are rounded to 3 decimals before any comparison.
* **One flight rule**: fleeing without attacking is always R3; force then follows the ORIGINAL offence's severity (S1
  none, S2+ non-lethal, never lethal). `evading_arrest` (S1) and `resisting_arrest` (S2) are added charges with their
  own severity and never change a warrant's `basis_severity`.
* **Drawn weapon vs attack**: a drawn weapon raises the allowed force by one step, at most F2; only an attack begun
  reaches R5/R6. After a yield, a blow is judged by when it BEGAN: begun after it is excessive however soon it lands.
* **Unknown information is never verified**: unknown Morality counts as 3 (most restrained) and can never make an
  accomplice or anything stronger than a refusal; an unknown original severity counts as S1; an unrecorded swing start
  is judged by its landing; an unknown crime faction is written 'unknown'. Each use is stored with the row
  (`provisional_json`) and logged ("provisional policy used").
* **Live effect with the flag on** (`gate.py`, called from `filter_tool_actions`): a follower's Mantella Attack on
  someone other than the player is judged, and a refusing follower is taken out of the call (no sources left: the
  call is dropped); ReportCrime amounts snap to the vanilla table; ReportCrime / AbsolveCrime are written to the
  `bounty_entry` ledger (charge, crime faction, amount, reason, the exact report an absolve reverses; violent charges
  are never absolved; `ledger.void` corrects an entry). A player line ordering a follower present to attack or arrest
  someone present gives a per-turn note with the follower's decision, and guards and followers recall live warrants
  they know and their own recent decisions. With the flag off none of this runs.
* **Not live in E1**: warrants, arrest encounters, rulings and bystanders have no game records yet (E2/E4); they come
  from the tests and the dev tool. `transitions.py` is a Python MODEL of the E4 Resisting faction design, not proof of
  engine behaviour; every engine assumption is an open in-game question.
* Review: `python -m livingworld.enforce.dev check | demo | show --db <World>.sqlite --ledger` (`show` opens the
  database read-only).
