"""The bridge between upstream Mantella and the Living World store.

``GameStateManager`` calls these hooks at a few points (each marked ``LIVINGWORLD PATCH``).
The hooks only record; they never change what Mantella sends to the game, and any error inside
them is logged and swallowed so the store can never break a conversation.

Ending a conversation queues a memory-extraction job that a background thread runs, so the game
never waits on it. Switched on with the environment variable ``MANTELLA_LIVING_WORLD=1``. Off by default until
Milestone 1 is complete.
"""
from __future__ import annotations

import functools
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from livingworld.memory.extraction import Extractor
from livingworld.memory.jobs import JobQueue, JobWorker
from livingworld.memory import backfill
from livingworld.memory import summary_timeline
from livingworld.memory import settings as memory_settings
from livingworld.memory.recall import mark_rehearsed_rows, recall_for
from livingworld.dialogue import debug_lines, context_prep
from livingworld import mood as moods
from livingworld.bodylang import (adult_gestures_enabled, body_language_enabled, conv_anim_enabled, gesture_notices,
                                  passive_body_enabled,
                                  gestures_enabled, handshake_enabled, salute_enabled)
from livingworld.bodylang import face_test
from livingworld.bodylang.presence import gesture_group, is_passive_record, is_presence
from livingworld.bodylang.service import BodyLanguage
from livingworld.social import familiarity
from livingworld.dialogue import asr_hud, hearing, leads as player_leads
from livingworld.dialogue import cavalry_orders, joins, place, promises, trips, undress_words
from livingworld.dialogue import private_notes
from livingworld.dialogue import turn_back
from livingworld.dialogue import party
from livingworld.voice import tone as voice_tone
from livingworld.squad import squad_enabled, service as squad_service, words as squad_words
from livingworld.lordship import lordship_debug_enabled, lordship_enabled
from livingworld.lordship import debug as lordship_debug, prompts as lordship_prompts, reckoning as lordship_reckoning
from livingworld.diplomacy import diplomacy_debug_enabled, diplomacy_enabled
from livingworld.law import law_enabled, literacy as law_literacy
from livingworld.diplomacy import catchup as diplomacy_catchup, debug as diplomacy_debug, prompts as diplomacy_prompts
from livingworld import fog
from livingworld.evidence import enabled as evidence_enabled, prompts as evidence_prompts, review as evidence_review
from livingworld.territory import territory_debug_enabled, territory_enabled
from livingworld.territory import debug as territory_debug, gossip as territory_gossip, ingest as territory_ingest
from livingworld.territory import prompts as territory_prompts, records as territory_records
from livingworld.wardens import wardens_debug_enabled, wardens_enabled
from livingworld.wardens import debug as wardens_debug, prompts as wardens_prompts
from livingworld.company import company_debug_enabled, company_enabled
from livingworld.intel import intel_debug_enabled, intel_enabled
from livingworld.governance import governance_debug_enabled, governance_enabled
from livingworld.courier import courier_debug_enabled, courier_enabled
from livingworld.enforce import enforce_enabled
from livingworld import initiative as initiative_flags
from livingworld.crisis import crisis_debug_enabled, crisis_enabled
from livingworld.intel import debug as intel_debug
from livingworld.continuity import continuity_enabled, service as continuity
from livingworld.continuity import resume as conv_resume
from livingworld.spatial import spatial_enabled, service as spatial_service
from livingworld import diary
from livingworld.diary import service as diaries
from livingworld.fog import places as fog_places, service as fog_names
from livingworld.grounding import claims as place_claims, prompt as place_prompt
from livingworld.grounding import detect as place_detect
from livingworld.grounding.gazetteer import gazetteer as place_gazetteer
from livingworld.perception import awareness, outfit as outfit_manager
from livingworld.perception.intoxication import drink_state
from livingworld.perception.pipeline import PerceptionPipeline
from livingworld import touch
from livingworld.touch import consent as touch_consent, words as touch_words
from livingworld.social.traits import seed_traits_from_bio
from livingworld.social.world import SocialWorld
from livingworld.work import tasks_enabled
from livingworld.guard import guard_debug_enabled, guard_enabled
from livingworld.intimacy import intimacy_enabled
from livingworld.store.minors import is_child
from livingworld.intimacy import scenes as intimate_scenes
from livingworld.intimacy import confront
from livingworld.guard import hud as duty_hud
from livingworld.guard import decency, enlist_words, identity_guard, names as guard_names, prompts as guard_prompts, training_words, uniform
from livingworld.social import side_jobs, surrender, wingman
from livingworld.bodylang.peek import KEY_PEEK_ON, peek_enabled
from livingworld.guard.profiles import GuardFacts
from livingworld.guard.service import ACTIONS as GUARD_ACTIONS, ENLIST as GUARD_ENLIST, Guard, Scene as GuardScene
from livingworld.work import words as task_words
from livingworld.work.service import ACTIONS as TASK_ACTIONS, AGREE as TASK_AGREE, Scene as WorkScene, Work
from livingworld.perception.records import KEY_ATTIRE, BadRecord, parse_record, records_from_context
from livingworld.perf import llm_usage
from livingworld.perf.llm_usage import insert_usage
from livingworld.perf.game_records import split_perf_records
from livingworld.perf.monitor import PerfMonitor
from livingworld.perf.stats import STATS as PERF
from livingworld.store.conversation_log import ConversationLog
from livingworld import speech as speech_flags
from livingworld.speech import audit as speech_audit, normalize as speech_norm, quality as speech_quality, vocabulary as speech_vocab
from livingworld.speech import terms as speech_terms
from livingworld.speech.layer import SpeechLayer, Turn as SpeechTurn
from livingworld.store.timeline import resolve_load
from livingworld.store.identity import (ActorIdentity, FormId, IdentityRegistry, VoiceBindingConflict,
                                        game_voice_changed)
from livingworld.store.world_store import WorldStore
from livingworld.store import worlds
from livingworld.store import rebind
from src import utils
from src.http.communication_constants import communication_constants as comm_consts

logger = utils.get_logger()

ENV_VAR = "MANTELLA_LIVING_WORLD"
EXTRACT_JOB = "extract_conversation"

# Sent by the Living World build of Mantella-Spell with each conversation start
KEY_TIMELINE_ID = "mantella_lw_timeline_id"            # timeline stored in the save (also sent back)
KEY_LOAD_NONCE = "mantella_lw_load_nonce"              # random number picked at each game load
KEY_LOADED_GAME_DAYS = "mantella_lw_loaded_game_days"  # game days passed + 1 when the save loaded
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

# Mood meter and quiet vanilla chatter: on with the Living World unless switched off
MOOD_ENV = "MANTELLA_LW_MOOD_METER"
QUIET_ENV = "MANTELLA_LW_QUIET_CHATTER"
KEY_MOOD = "mantella_lw_mood"                    # sent with an NPC line: the meter text to show
KEY_QUIET_CHATTER = "mantella_lw_quiet_chatter"  # sent with the start reply: mute vanilla chatter until the end
KEY_WANTS_A_WORD = "mantella_lw_wants_a_word"    # sent with the start reply: people with work to offer (game side: W2)
KEY_BODY_ON = "mantella_lw_body_on"              # sent with the start reply: body language on or off (game side)
KEY_GESTURES_ON = "mantella_lw_gestures_on"      # sent with the start reply: VR gestures on or off (game side)
KEY_GESTURE_NOTICES = "mantella_lw_gesture_notices"   # start reply: show each recognised gesture (for tuning)
KEY_HANDSHAKE_ON = "mantella_lw_handshake_on"          # start reply: handshake gesture (MANTELLA_LW_HANDSHAKE)
KEY_SALUTE_ON = "mantella_lw_salute_on"                # start reply: salute gesture (MANTELLA_LW_SALUTE)
KEY_ADULT_GESTURES_ON = "mantella_lw_adult_gestures_on"   # start reply: adult gestures (MANTELLA_LW_ADULT_GESTURES=1)
KEY_PASSIVE_BODY_ON = "mantella_lw_passive_body_on"    # start reply: crowding, step back, stare (MANTELLA_LW_PASSIVE_BODY=1)
KEY_CONV_ANIM_ON = "mantella_lw_conv_anim_on"          # start reply: listening/thinking head and eyes (MANTELLA_LW_CONV_ANIM)
KEY_BODY = "mantella_lw_body"                    # sent with an NPC line: changed expression profiles ('Name|comfort|gaze|guard|step')
KEY_HINTS = "mantella_lw_hints"                  # sent with the first NPC line: what the player overhears (S2)
KEY_GUARD_ISSUE = "mantella_lw_guard_issue"      # sent with an NPC line: items handed to the player ('Name|plugin|0xID;...', for logs)
KEY_GUARD_ISSUE_IDS = "mantella_lw_guard_issue_ids"          # ...the same items as plugin-relative form IDs (the game reads these)
KEY_GUARD_ISSUE_PLUGINS = "mantella_lw_guard_issue_plugins"  # ...and the plugin each one comes from
KEY_GUARD_ISSUE_COUNTS = "mantella_lw_guard_issue_counts"    # ...and how many of each (wages: the gold)
KEY_GUARD_BED_ID = "mantella_lw_guard_bed_id"            # the barracks bunk: plugin-relative REFR id
KEY_GUARD_BED_PLUGIN = "mantella_lw_guard_bed_plugin"
KEY_GUARD_BED_OWN = "mantella_lw_guard_bed_own"          # True: make it the player's; False: unowned again
KEY_GUARD_CHEST_ID = "mantella_lw_guard_chest_id"        # a footlocker (CONT base, plugin-relative id) to place by the bunk
KEY_GUARD_CHEST_PLUGIN = "mantella_lw_guard_chest_plugin"
# G2f arrests: someone the player arrested (by name, as in the conversation) and what the rules decided they do
KEY_GUARD_ARREST_NAME = "mantella_lw_guard_arrest_name"
KEY_GUARD_ARREST_MODE = "mantella_lw_guard_arrest_mode"    # 'submit' (follows to the cells) | 'flee' | 'fight'
KEY_GUARD_ARREST_ID = "mantella_lw_guard_arrest_id"        # int: the arrest (sent back on jail records as task=)
KEY_GUARD_ARREST_DAYS = "mantella_lw_guard_arrest_days"    # float: game days in the cell
KEY_GUARD_JAIL_ID = "mantella_lw_guard_jail_id"            # int: the prisoner marker (REFR, plugin-relative) in the cell
KEY_GUARD_JAIL_PLUGIN = "mantella_lw_guard_jail_plugin"
KEY_GUARD_RELEASE = "mantella_lw_guard_release"            # int[]: arrests whose prisoner is let out now
# G2e shift encounters: the watch windows of the duty in hand (task 0 clears them), sent when they change
KEY_GUARD_WATCH_TASK = "mantella_lw_guard_watch_task"    # int: the duty (task id); 0 = no windows
KEY_GUARD_WATCH_END = "mantella_lw_guard_watch_end"      # float: game days (+1, like the records' gt) the shift ends
KEY_GUARD_WATCH_AT = "mantella_lw_guard_watch_at"        # float[]: when each window falls due
KEY_GUARD_WATCH_WIN = "mantella_lw_guard_watch_win"      # int[]: the window's number (sent back in the watch record)
KEY_GUARD_WATCH_KIND = "mantella_lw_guard_watch_kind"    # int[]: 1 = someone comes over (else notice), 0 = notice
KEY_GUARD_WATCH_OBS = "mantella_lw_guard_watch_obs"      # string[]: what the player notices if nobody comes over
KEY_GUARD_WATCH_COOLDOWN = "mantella_lw_guard_watch_cooldown"   # float: days before the same person comes over again
# The duty in hand as a journal objective (guard/hud.py, LWGuardDuty.esp), sent when it changes
KEY_DUTY_HUD_TASK = "mantella_lw_duty_hud_task"          # int: the duty (task id); 0 = none: close the quest
KEY_DUTY_HUD_TEXT = "mantella_lw_duty_hud_text"          # string: the duty line, without the clock
KEY_DUTY_HUD_END = "mantella_lw_duty_hud_end"            # float: game days (+1) the shift ends; 0 = no shift
KEY_DUTY_HUD_READY = "mantella_lw_duty_hud_ready"        # float: when it may be reported; -1 = not yet
KEY_DUTY_HUD_REPORT_BY = "mantella_lw_duty_hud_report_by"   # float: missed after this; 0 = none
KEY_DUTY_HUD_SEEN = "mantella_lw_duty_hud_seen"          # bool: seen at the post / dealt with
KEY_DUTY_HUD_BOSS = "mantella_lw_duty_hud_boss"          # string: whom to report to
KEY_DUTY_HUD_BOSS_ID = "mantella_lw_duty_hud_boss_id"    # int: their reference, plugin-relative (0 = no marker)
KEY_DUTY_HUD_BOSS_PLUGIN = "mantella_lw_duty_hud_boss_plugin"
KEY_DUTY_HUD_OUTCOME = "mantella_lw_duty_hud_outcome"    # string, with task 0: 'done' | 'failed' | ''
KEY_DUTY_HUD_LAST = "mantella_lw_duty_hud_last"          # int, with task 0: the duty that outcome is about
KEY_DUTY_HUD_EVERY = "mantella_lw_duty_hud_every"        # float: real seconds between reminders; 0 = only on change
KEY_DUTY_HUD_TARGET_ID = "mantella_lw_duty_hud_target_id"  # int: map marker of the duty's place (bandit camp), 0 = none
KEY_DUTY_HUD_TARGET_PLUGIN = "mantella_lw_duty_hud_target_plugin"
# Sent by the Living World build of Mantella-Spell (guard careers): per actor, and in the context
KEY_IS_GUARD = "mantella_lw_is_guard"            # actor: Actor.IsGuard()
KEY_FOLLOWER = "mantella_lw_follower"            # actor: the player's follower (teammate or follower faction)
KEY_CRIME_FACTION = "mantella_lw_crime_faction"  # actor: form ID of Actor.GetCrimeFaction()
KEY_CRIME_PLUGIN = "mantella_lw_crime_plugin"    # actor: the plugin that faction comes from
KEY_PLAYER_BOUNTY = "mantella_lw_player_bounty"  # actor: the player's crime gold in that faction
KEY_THANE_OF = "mantella_lw_thane_of"            # context: holds the player is thane of


def _never_raises(func: Callable) -> Callable:
    @functools.wraps(func)
    def wrapper(self: "LivingWorld", *args, **kwargs):
        if not self.enabled:
            return None
        try:
            return func(self, *args, **kwargs)
        except Exception:
            self.errors += 1
            logger.exception(f"Living World: {func.__name__} failed; Mantella carries on without it")
            return None
    return wrapper


class LivingWorld:
    latest: "LivingWorld | None" = None   # the most recently created instance (used by tests)
    start_workers: bool = True            # tests switch this off to run jobs by hand
    _context_prep: "context_prep.ContextPrep | None" = None   # group talk: recall read while the player speaks

    def __init__(self, save_folder: str, enabled: bool = True, default_tts_service: str = "unknown") -> None:
        self.save_folder = save_folder
        self.default_tts_service = default_tts_service
        self.enabled = enabled
        self.errors = 0
        self._stores: dict[str, WorldStore] = {}
        self._world_by_name: dict[str, str] = {}          # name-based world id -> world it was resolved to
        self.store: WorldStore | None = None
        self._identities: dict[str, ActorIdentity] = {}   # Mantella's 6-digit ref id -> full identity
        self._npc_ids: dict[str, int] = {}                # Mantella's 6-digit ref id -> npc_id
        self._present: set[int] = set()
        self.conv_id: int | None = None
        self._context: Any = None
        self._pending = False
        self._workers: dict[str, JobWorker] = {}
        self.complete: Callable[[str, str], str | None] | None = None
        self._last_recall: dict[int, tuple[list[int], list[int]]] = {}  # npc_id -> (know_ids, mem_ids) in their last prompt
        self._rehearsed: set[tuple[int, int]] = set()   # (conv_id, npc_id) already counted as recalled
        self._topic_told: set[tuple[int, int, int]] = set()   # (conv_id, npc_id, mem_id) already raised by a place named
        self._attire_now: dict[int, awareness.AttireNow] = {}   # latest attire snapshot from the game, by npc_id
        from livingworld.perception import overhear as _overhear, senses as _senses
        self.senses = enabled and _senses.enabled()           # shared sense gate (perception/senses.py)
        self._overhear = _overhear.OverhearTracker()           # bystanders' share of the talk (perception/overhear.py)
        self.mood_meter = enabled and os.environ.get(MOOD_ENV, "").strip().lower() not in _OFF
        self.quiet_chatter = enabled and os.environ.get(QUIET_ENV, "").strip().lower() not in _OFF
        self._moods_shown: dict[int, str] = {}      # npc_id -> meter text the game last showed
        self._moods_to_send: dict[str, str] = {}    # speaker ref id -> meter text to send with their next line
        self._social: dict[int, SocialWorld] = {}   # id(store) -> reputation and gossip for that world
        self._social_refreshed: int | None = None   # conv_id the social world was last brought up to date for
        self._hints_to_send: list[str] = []         # overheard hints for the next NPC line (social/hints.py)
        self._after_load = False                     # the first conversation since a game load is still to come
        self.resume = enabled and conv_resume.resume_enabled()   # pick a conversation back up after a load
        self._resume_request: int | None = None     # conversation id the loaded save was in (start request)
        self._attribution_notes: list = []          # dialogue/attribution.py: corrections, each private to one NPC
        self.tasks = enabled and tasks_enabled()    # NPC tasks and shared work (livingworld/work)
        self._work: dict[int, Work] = {}            # id(store) -> tasks for that world
        self._work_refreshed: int | None = None     # conv_id tasks were last brought up to date for
        self.task_words = self.tasks and task_words.words_enabled()   # "I'll help you" / "Thank you!" agrees (MANTELLA_LW_TASK_WORDS=0 off)
        self._help_offered = False                  # the player's last line offered help with the work
        self._npc_last: str | None = None           # the last NPC sentence (did it ask for help?)
        self.guard = enabled and guard_enabled()    # guard careers (livingworld/guard)
        self.guard_debug = enabled and guard_debug_enabled()
        self._guard: dict[int, Guard] = {}          # id(store) -> guard careers for that world
        self._guard_facts: dict[str, GuardFacts] = {}   # Mantella's 6-digit ref id -> what the game said
        self._followers: dict[str, bool] = {}           # Mantella's 6-digit ref id -> the player's follower right now
        self._thane_of: tuple[str, ...] = ()        # holds the game says the player is thane of
        self._guard_sent: set[int] = set()          # id(sentence) whose guard actions were handled
        self._guard_refreshed: int | None = None    # conv_id whose duties/probation were brought up to date
        self._player_said: str | None = None        # the player's last line (kept with a duty report)
        self._watch_sent: tuple | None = None       # G2e: the watch plan last sent to the game this conversation
        self._duty_hud_sent: tuple | None = None    # the duty objective last sent to the game this conversation
        self.keep_promises = enabled and promises.promises_enabled()   # NPCs do what they say (MANTELLA_LW_KEEP_PROMISES=0 turns off)
        self.trips = enabled and trips.trips_enabled()   # "let's go to X" sets off after the player's yes (MANTELLA_LW_TRIPS=0 off)
        self._trips: trips.TripPlanner | None = None   # this conversation's trip question and confirmed trip
        self.undress_prompt = enabled and undress_words.enabled()   # "taking off my tunic" -> yes/no -> Undress (MANTELLA_LW_UNDRESS_PROMPT=0 off)
        self._undress: undress_words.UndressPlanner | None = None   # this conversation's undress question and the player's yes
        self.cavalry_voice = enabled and cavalry_orders.enabled()   # "Mount up!" moves the riders (MANTELLA_LW_CAVALRY_VOICE=0 off)
        self._cavalry: cavalry_orders.CavalryVoice | None = None    # this conversation's spoken cavalry orders
        self.hearing = enabled and hearing.hearing_enabled()   # catch misheard speech (MANTELLA_LW_HEARING=0 turns off)
        self.speech = enabled and speech_flags.speech_enabled()   # speech normalization + intent (MANTELLA_LW_SPEECH=0 turns off)
        self._speech: SpeechLayer | None = None
        self.speech_prime = enabled and speech_terms.prime_enabled()    # Skyrim words in Whisper's hint (MANTELLA_LW_SPEECH_PRIME=0 off)
        self.period_words = enabled and speech_terms.period_enabled()   # no modern words from NPCs (MANTELLA_LW_PERIOD_WORDS=0 off)
        self.turn_back = enabled and turn_back.enabled()   # fewer "How about you?" (MANTELLA_LW_TURN_BACK=0 turns off)
        self._turn_back = turn_back.TurnBackTrimmer()   # who handed a question back, and when
        self.asr_hud = enabled and asr_hud.enabled()   # show what speech recognition heard (MANTELLA_LW_ASR_HUD=0 turns off)
        self.tone = enabled and voice_tone.enabled()   # tone wheel + NPCs judging the voice (MANTELLA_LW_TONE=0 off)
        self._tone_state = None      # livingworld.voice.live.ToneState, made on first use
        self._live_voice = None      # livingworld.voice.live.LiveVoice while the capture layer (AUDIO_V2) is on
        self._tone_hud: list[str] = []   # [Tone] lines for the next reply to the game
        self.leads = enabled and player_leads.leads_enabled()  # ask about a lead without its name (MANTELLA_LW_LEADS=0 turns off)
        self._lead_ask: str | None = None           # the player's last line, while it asks after someone
        self._lead_learned: set[str] = set()        # names learned from that line and its answers
        self.perf_monitor: PerfMonitor | None = None  # MANTELLA_LW_PERF=1 (see livingworld/perf)
        self.body_language = enabled and body_language_enabled()   # MANTELLA_LW_BODY_LANGUAGE=0 turns off
        self.face_test = self.body_language and face_test.enabled()  # 'debug face happy' (MANTELLA_LW_FACE_TEST=0 off)
        self._face_to_send: str | None = None
        self._body: dict[int, BodyLanguage] = {}    # id(store) -> body language for that world
        self.intimacy = enabled and intimacy_enabled()   # OStim scenes (livingworld/intimacy); MANTELLA_LW_INTIMACY=0 off
        self._scenes_now: list[intimate_scenes.SceneNow] = []   # scenes running near the player, from the game's snapshot
        self._scene_records: list[Any] = []         # that snapshot's records, stored if still running at close
        self._scene_seers = intimate_scenes.SceneSeers()   # who each running scene's snapshots showed seeing it
        self.touch = enabled and touch.enabled()    # touch consent (livingworld/touch); MANTELLA_LW_TOUCH_CONSENT=0 off
        self._touch: touch_consent.Desk | None = None   # this conversation's agreements to be touched
        self.confront = self.intimacy and confront.enabled()   # partners who catch each other speak up; MANTELLA_LW_CONFRONT=0 off
        self._fine_sent: set[int] = set()           # lines whose PayFine was handled
        self._held_actions: dict[str, list[dict[str, Any]]] = {}   # speaker ref id -> actions from an action-only reply
        self.squad = enabled and squad_enabled()   # temporary squads (livingworld/squad); MANTELLA_LW_SQUAD=0 off
        self.party = enabled and party.enabled()   # a companion speaks for the player (dialogue/party.py); MANTELLA_LW_PARTY_COMMAND=0 off
        self._floor = party.Floor()                # who speaks for the player in this conversation
        self._last_npc_speaker: str | None = None  # name of the NPC who spoke last (party: who 'him' / 'her' is)
        self.lordship = enabled and lordship_enabled()   # Plains Wardens charter (livingworld/lordship); OFF unless MANTELLA_LW_LORDSHIP=1
        self.lordship_debug = enabled and lordship_debug_enabled()
        self._lordship_refreshed: int | None = None     # conv_id whose monthly reckonings were caught up
        self.diplomacy = enabled and diplomacy_enabled()   # diplomatic memory (livingworld/diplomacy); OFF unless MANTELLA_LW_DIPLOMACY=1
        self.diplomacy_debug = enabled and diplomacy_debug_enabled()
        self._diplomacy_refreshed: int | None = None    # conv_id whose diplomacy was caught up
        self.evidence = enabled and evidence_enabled()     # investigations (livingworld/evidence); MANTELLA_LW_EVIDENCE=0 off
        self._evidence_refreshed: int | None = None     # conv_id whose overdue investigations were reviewed
        self.territory = enabled and territory_enabled()   # camps held by the Thalmor/Wardens (livingworld/territory); OFF unless MANTELLA_LW_TERRITORY=1
        self.territory_debug = enabled and territory_debug_enabled()
        self._territory_refreshed: int | None = None    # conv_id whose news was spread
        self.wardens = enabled and wardens_enabled()   # Plains Wardens detachments (livingworld/wardens); OFF unless MANTELLA_LW_WARDENS=1
        self.wardens_debug = enabled and wardens_debug_enabled()
        self._wardens_seen: tuple | None = None          # (conv_id, player line) whose orders were read
        self._wardens_refreshed: int | None = None       # conv_id whose detachments were looked after
        self.company = enabled and company_enabled()   # The First Ten, the Whiterun Company (livingworld/company); OFF unless MANTELLA_LW_COMPANY=1
        self.company_debug = enabled and company_debug_enabled()
        self._company_seen: tuple | None = None          # (conv_id, player line) already read for company words
        self._company_do: list[str] = []                 # what the player's words asked the company plugin to do
        self._territory_do: list[str] = []               # "debug territory occupy ..." orders for LWTerritory.esp
        self.intel = enabled and intel_enabled()   # information exchange (livingworld/intel); OFF unless MANTELLA_LW_INTEL=1
        self.intel_debug = enabled and intel_debug_enabled()
        self._intel_refreshed: int | None = None         # conv_id whose networks were caught up
        self._intel_seen: tuple | None = None            # (conv_id, player line) already read for approvals
        self._intel_reports: dict[tuple, list[str]] = {}  # (conv_id, npc_id) -> the report lines said in it
        self.governance = enabled and governance_enabled()   # the Steward's Desk (livingworld/governance); OFF unless MANTELLA_LW_GOVERNANCE=1
        self.governance_debug = enabled and governance_debug_enabled()
        self._gov_refreshed: int | None = None           # conv_id whose court days were caught up
        self._gov_seen: tuple | None = None              # (conv_id, player line) already read at the desk
        self._gov_lines_said: set[tuple] = set()         # (conv_id, npc_id) whose court lines (and report) were given
        self._gov_desk = None                            # this conversation's open question at the steward's desk
        self.courier = enabled and courier_enabled()     # the courier network (livingworld/courier); OFF unless MANTELLA_LW_COURIER=1
        self.enforce = enabled and enforce_enabled()     # bounty, arrest and lawful hostility E1 (livingworld/enforce); OFF unless MANTELLA_LW_ENFORCE=1
        self._enforce_seen: tuple | None = None          # (conv_id, player line) already read for orders
        self.courier_debug = enabled and courier_debug_enabled()
        self.crisis = enabled and crisis_enabled()       # the Whiterun Crisis (livingworld/crisis); OFF unless MANTELLA_LW_CRISIS=1
        self.crisis_debug = enabled and crisis_debug_enabled()
        self._crisis_refreshed: int | None = None        # conv_id whose crisis days were worked
        self._courier_seen: set[tuple] = set()           # (conv_id, npc_id) whose courier meeting was settled
        self._courier_lines: dict[tuple, list[str]] = {} # (conv_id, npc_id) -> the sender's courier prompt lines
        self.initiative = enabled and initiative_flags.enabled()   # companions speak up (livingworld/initiative); OFF unless MANTELLA_LW_INITIATIVE=1
        self._initiative = None                          # InitiativeService, made on first use
        self._init_talk = None                           # the remark whose conversation is running (service.Pending)
        self._init_opened = False                        # its stand-in opening line was given
        self._init_waits = 0                             # player turns waited for since the remark was spoken
        self._gov_give_ledger = False                    # the post was accepted: hand the Court Ledger over with the next line
        from livingworld.social.scenes.manager import SceneDesk
        self._scenes = SceneDesk(self)   # autonomous social scenes (livingworld/social/scenes); OFF unless MANTELLA_LW_SOCIAL=1
        self.law = enabled and law_enabled()       # legal code + legal knowledge by role (livingworld/law); OFF unless MANTELLA_LW_LAW=1
        self._squad_notes: list[str] = []          # for the dialogue model with the player's next line
        self._squad_seen: tuple[int, str] | None = None   # (conversation, player line) already read for squad words
        self.asked_joins = enabled and joins.joins_enabled()   # only add people the player asked for (MANTELLA_LW_ASKED_JOINS=0 off)
        self.place = enabled and place.place_enabled()   # tell NPCs whether they are outdoors or inside (MANTELLA_LW_PLACE=0 off)
        self.grounding = enabled and place_claims.enabled()   # real places only, invented ones kept as claims (MANTELLA_LW_GROUNDING=0 off)
        self._place_notes: list[str] = []            # private notes after an NPC named a place the game does not have
        self._place_people: set[str] | None = None   # names of people, so 'ask Vekel' is not taken for a place
        self._place_told: set[tuple[str, str]] = set()  # near-miss names already corrected this conversation
        self._place_pending: tuple[str, str | None] | None = None   # (unknown place name the player said, likely real one)
        self._place_hud: list[str] = []               # in-game prompt lines, shown with the [Mic] lines
        self._grounding_scanned: set[str] = set()     # world databases whose older lines have been scanned once
        self.decency = enabled and decency.enabled()   # guards tell a naked player to cover up; MANTELLA_LW_DECENCY=0 off
        self.summary_rollback = enabled and os.environ.get("MANTELLA_LW_SUMMARY_ROLLBACK", "").strip().lower() not in {
            "0", "false", "no", "off"}   # Mantella's own summaries roll back with the save
        self._surrender_pending: set[str] = set()
        self._surrender_done: set[str] = set()
        self._surrender_all: set[str] = set()
        self._surrender_sent: set[str] = set()
        self.surrender = enabled and surrender.enabled()   # a survivor begs for their life; MANTELLA_LW_SURRENDER=0 off
        self.wingman = self.surrender and wingman.enabled()   # ...and plays the player's wingman; MANTELLA_LW_WINGMAN=0 off
        self.side_jobs = self.surrender and side_jobs.enabled()   # ...and steals or flirts for coin in Whiterun; MANTELLA_LW_SALONIA_JOBS=0 off
        self._desk: side_jobs.Desk | None = None   # this conversation's side job words, notices and orders
        self.peek = enabled and peek_enabled()   # women's eyes drift to a naked player; MANTELLA_LW_PEEK=0 off
        self.fog = enabled and fog.fog_enabled()    # names and places unknown until told (livingworld/fog); MANTELLA_LW_FOG=0 off
        self._fog_labels: dict[str, str | None] = {}   # Mantella's 6-digit ref id -> what the game shows while unknown
        self._fog_reveal: list[str] = []            # real names the player learned, for the next NPC line
        self._fog_notes: list[str] = []             # names learned since the player last spoke, for the dialogue model
        self._fog_game = False                      # the game build hides names (it sends the player's fog label)
        self.diary = enabled and diary.diary_enabled()   # private diaries (livingworld/diary); MANTELLA_LW_DIARY=0 off
        self._ref_raw: dict[str, int] = {}          # Mantella's 6-digit ref id -> the form ID exactly as the game sent it
        self.guard_names = self.guard and guard_names.enabled()   # generic guards show their own name; MANTELLA_LW_GUARD_NAMES=0 off
        self._guard_names_sent: dict[int, str] = {}  # npc_id -> the name sent to the game this conversation
        self._identity_notes: list[str] = []         # corrections for the dialogue model after a false name claim
        self._identity_told: set[tuple[int, int]] = set()   # (claimant, owner) already corrected this conversation
        self._bios: dict[int, str] = {}             # npc_id -> Mantella bio, for the diary writer
        self.personality = None                     # adult women's personality profiles; MANTELLA_LW_PERSONALITY=0 off
        if enabled:
            from livingworld.personality import bridge as personality_bridge
            if personality_bridge.enabled():
                from livingworld.personality.service import PersonalityService
                self.personality = PersonalityService(save_folder)
        LivingWorld.latest = self

    @classmethod
    def from_environment(cls, config: Any) -> "LivingWorld":
        enabled = os.environ.get(ENV_VAR, "").strip().lower() in _ON
        if enabled:
            logger.log(23, f"Living World store is on ({ENV_VAR}).")
        tts = getattr(config, "tts_service", None)
        world = cls(config.save_folder, enabled, str(getattr(tts, "value", tts) or "unknown"))
        if enabled and world.grounding:   # the installed game's places, mods included (grounding/refresh.py)
            try:
                from livingworld.grounding import refresh as places_refresh
                if cls.start_workers:
                    places_refresh.start(config.save_folder, getattr(config, "mod_path_base", None)
                                         or getattr(config, "mod_path", None))
            except Exception:
                logger.exception("Living World: could not start the place scan; using the vanilla place list")
        try:   # VR performance monitor (MANTELLA_LW_PERF=1): watches only, works with the store on or off
            world.perf_monitor = PerfMonitor.from_environment(config.save_folder)
            if world.perf_monitor and cls.start_workers:
                world.perf_monitor.start()
        except Exception:
            logger.exception("Living World: the performance monitor could not start; carrying on without it")
            world.perf_monitor = None
        return world

    def attach_llm(self, client: Any, config: Any) -> None:
        """Use Mantella's summary client (or main client) for background extraction calls."""
        from src.llm.message_thread import message_thread
        from src.llm.messages import UserMessage

        class VerbatimUserMessage(UserMessage):
            # Mantella's UserMessage collapses newlines; the transcript needs one line per utterance
            def get_formatted_content(self) -> str:
                return self.text

        def complete(system: str, user: str) -> str | None:
            messages = message_thread(config, system)
            messages.add_message(VerbatimUserMessage(config, user))
            background = getattr(client, "background_request_call", None)
            if background is not None and memory_settings.memory_boost_enabled():
                # its own reply length and JSON mode: the spoken-reply cap (often 250 tokens) cut extraction off
                return background(messages, {"max_tokens": memory_settings.extract_max_tokens(), "temperature": 0.2},
                                  json_mode=True)
            return client.request_call(messages)
        self.complete = complete

    def wrap_memory(self, inner: Any) -> Any:
        """Wrap Mantella's memory so each NPC's own recalled rows are added to the prompt."""
        if not self.enabled:
            return inner
        from livingworld.memory.remembering import LivingWorldMemory
        return LivingWorldMemory(inner, self)

    # ---- hooks ----
    @_never_raises
    def actors_seen(self, actor_jsons: list[dict[str, Any]] | None) -> None:
        """Keep the full form IDs from the request, before Mantella truncates them."""
        for actor_json in actor_jsons or []:
            # the game has been seen to slip a non-actor entry into the list (an end-conversation request); skip
            # it rather than drop every actor after it
            if not isinstance(actor_json, dict) or comm_consts.KEY_ACTOR_BASEID not in actor_json \
                    or comm_consts.KEY_ACTOR_REFID not in actor_json or comm_consts.KEY_ACTOR_NAME not in actor_json:
                logger.debug(f"Living World: skipped an actor entry with no form IDs: {str(actor_json)[:200]}")
                continue
            identity = ActorIdentity.from_actor_json(actor_json)
            self._identities[identity.ref.mantella_id] = identity
            try:
                self._ref_raw[identity.ref.mantella_id] = int(actor_json[comm_consts.KEY_ACTOR_REFID])
            except (KeyError, TypeError, ValueError):
                pass
            if KEY_FOLLOWER in actor_json:
                self._followers[identity.ref.mantella_id] = bool(actor_json.get(KEY_FOLLOWER))
            if self.guard and KEY_IS_GUARD in actor_json:
                faction = actor_json.get(KEY_CRIME_FACTION)
                bounty = actor_json.get(KEY_PLAYER_BOUNTY)
                self._guard_facts[identity.ref.mantella_id] = GuardFacts(
                    bool(actor_json.get(KEY_IS_GUARD)), actor_json.get(KEY_CRIME_PLUGIN) or None,
                    f"0x{int(faction) & 0xFFFFFF:08X}" if faction else None,
                    int(bounty) if bounty is not None else None)
            if fog.KEY_FOG_LABEL in actor_json:
                if identity.is_player:
                    self._fog_game = True
                self._fog_labels[identity.ref.mantella_id] = str(actor_json.get(fog.KEY_FOG_LABEL) or "").strip() or None

    @_never_raises
    def perceived(self, context_json: dict[str, Any] | None) -> int:
        """Store the perception records the game queued since its last request (see ``perception/``).
        Runs before Mantella reads the rest of the request, so the first prompt already holds the new memories."""
        started = time.perf_counter()
        if self.guard and isinstance(context_json, dict) and KEY_THANE_OF in context_json:
            self._thane_of = tuple(str(h) for h in (context_json.get(KEY_THANE_OF) or []) if h)
        raw, perf_markers = split_perf_records(records_from_context(context_json), context_json)
        for marker in perf_markers:   # the game's own timing summaries go to the performance monitor only
            PERF.add_marker(marker)
        attire_raw = records_from_context(context_json, KEY_ATTIRE)
        if self.intimacy and self.store is not None and isinstance(context_json, dict) \
                and intimate_scenes.KEY_SCENE in context_json:
            self._scenes_now = self._scene_snapshot(records_from_context(context_json, intimate_scenes.KEY_SCENE))
        body_raw = [r for r in raw if is_presence(r)]   # body language records never reach the event pipeline
        switched = {"gestures": gestures_enabled(), "handshake": handshake_enabled(), "salute": salute_enabled(),
                    "adult": adult_gestures_enabled()}   # a game still sending a switched-off kind is ignored
        body_raw = [r for r in body_raw if switched.get(gesture_group(r) or "", True)]
        if not passive_body_enabled():   # passive perception off: a game still sending crowd/stare records is ignored
            body_raw = [r for r in body_raw if not is_passive_record(r)]
        raw = [r for r in raw if not is_presence(r)]
        rebind_raw = [r for r in raw if rebind.is_rebind_record(r)]
        if rebind_raw:   # before anyone is registered: the copy must already resolve to the NPC it replaces
            raw = [r for r in raw if not rebind.is_rebind_record(r)]
            if self.store is not None:
                self._rebind(rebind_raw)
        job_raw = [r for r in raw if side_jobs.is_job_record(r)]
        if job_raw:
            raw = [r for r in raw if not side_jobs.is_job_record(r)]
            if self.side_jobs and self.store is not None:
                self._side_job_records(job_raw)
        territory_raw = [r for r in raw if territory_records.is_territory_record(r)]
        if territory_raw:
            raw = [r for r in raw if not territory_records.is_territory_record(r)]
            if self.territory and self.store is not None:
                self._territory_records(territory_raw)
        from livingworld.company import records as company_records
        company_raw = [r for r in raw if company_records.is_company_record(r)]
        if company_raw:
            raw = [r for r in raw if not company_records.is_company_record(r)]
            if self.company and self.store is not None:
                self._company_records(company_raw)
        if body_raw and self.store is not None and self.body_language:
            try:
                self._body_for(self.store).ingest(body_raw)
            except Exception:
                self.errors += 1
                logger.exception("Living World: body language records failed; carrying on without them")
        if not (raw or attire_raw) or self.store is None:
            return 0
        pipeline = PerceptionPipeline(self.store)
        if self.intimacy:
            pipeline.scene_seers = self._scene_seers   # end and climax records also get the snapshots' seers
        outcomes = pipeline.ingest(raw + attire_raw)
        stored = len([o for o in outcomes if not o.duplicate])
        if self._touch is not None:
            try:
                self._touch_breaches(raw)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not check grabs against touch agreements; carrying on")
        if stored:
            self._social_for(self.store).appraise_new()   # what was seen becomes something people can pass on
        if attire_raw:
            self._attire_now = self._attire_snapshot(attire_raw, pipeline)
        kinds: dict[str, int] = {}
        for rec in raw:
            kind = rec.lower().split("|type=", 1)[-1].split("|", 1)[0] if "|type=" in rec.lower() else "?"
            kinds[kind] = kinds.get(kind, 0) + 1
        if attire_raw:
            kinds["attire_snapshot"] = len(attire_raw)
        PERF.records_ingested(kinds, (time.perf_counter() - started) * 1000)
        return stored

    def _scene_snapshot(self, scene_raw: list[str]) -> list[intimate_scenes.SceneNow]:
        """OStim scenes running near the player right now (an empty list when the game says none are)."""
        identities = IdentityRegistry(self.store)
        records, ids = [], {}
        for raw in scene_raw:
            try:
                record = parse_record(raw)
            except (BadRecord, ValueError) as e:
                logger.error(f"Living World: scene snapshot skipped ({e}): {raw[:200]}")
                continue
            records.append(record)
            for actor in [record.actor, record.target, record.party] + [w.actor for w in record.witnesses]:
                if actor is not None and actor.ref_id not in ids:
                    ids[actor.ref_id] = identities.ensure_npc(actor.identity(), record.game_time)
        self._scene_records = records
        self._scene_seers.note(records)
        return intimate_scenes.snapshot(records, ids)

    def _attire_snapshot(self, attire_raw: list[str], pipeline: PerceptionPipeline) -> dict[int, awareness.AttireNow]:
        records = []
        for raw in attire_raw:
            try:
                records.append(parse_record(raw))
            except (BadRecord, ValueError):
                continue   # already logged by the pipeline
        ids: dict[int, int] = {}
        for record in records:
            for actor in [record.actor] + [w.actor for w in record.witnesses]:
                if actor.ref_id not in ids:
                    ids[actor.ref_id] = pipeline.identities.ensure_npc(actor.identity(), record.game_time)
        return awareness.snapshot(records, ids, ids)

    def resolve_world(self, name_world: str, request: dict[str, Any]) -> str:
        """The world (database and Mantella summary folder) this conversation belongs to: the world key
        the save carries, so renaming the character keeps the same memories (see ``store/worlds.py``).
        Falls back to Mantella's name-based world when the Living World is off or anything goes wrong."""
        if not self.enabled:
            return name_world
        try:
            world = worlds.resolve_world(self.save_folder, name_world, request)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not work out the world key; using the player's name")
            return name_world
        if world != name_world:
            logger.log(23, f"Living World: '{name_world}' is kept in world '{world}' (same playthrough)")
        self._world_by_name[name_world] = world
        return world

    def world_for_name(self, name_world: str) -> str:
        """The world a name-based id was last resolved to this session (diary requests send the name)."""
        return self._world_by_name.get(name_world, name_world)

    @_never_raises
    def game_loaded(self, world_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Handle the save load the game reports with each conversation start (see ``store/timeline.py``).
        Returns extra reply keys: the world and the timeline id the game should keep in its save."""
        reply = {worlds.KEY_WORLD_KEY: world_id}
        self._resume_request = self._resume_id(request)
        nonce = request.get(KEY_LOAD_NONCE)
        if nonce is None or request.get(KEY_LOADED_GAME_DAYS) is None:
            return reply
        store = self._store_for(world_id)
        save_timeline = request.get(KEY_TIMELINE_ID) or None
        result = resolve_load(store, int(nonce), int(save_timeline) if save_timeline else None,
                              float(request[KEY_LOADED_GAME_DAYS]))
        if not result.repeated:
            self._after_load = True
            try:
                self._scenes.game_loaded()   # no social scene carries on across a save load
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not end the social scene after a load; carrying on")
            if result.branched:
                logger.log(23, f"Living World: an older save was loaded (game day {request[KEY_LOADED_GAME_DAYS]:.2f}); "
                               f"NPCs now forget everything after it (timeline {result.timeline_id}).")
            else:
                logger.log(23, f"Living World: save loaded on timeline {result.timeline_id}.")
        return {**reply, KEY_TIMELINE_ID: result.timeline_id}

    # ---- picking a conversation back up after a save load (continuity/resume.py) ----
    def _resume_id(self, request: dict[str, Any]) -> int | None:
        if not self.resume:
            return None
        try:
            value = int(request.get(conv_resume.KEY_RESUME_CONV) or 0)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def end_timestamp(self, end_timestamp: Any, request: dict[str, Any], context: Any) -> Any:
        """The end time to use for an end request. The game ends the conversation a save held when that save
        loads, and sends the loaded save's (earlier) time: that would stamp what was said after the save as if
        it came before it, and the loaded game would remember it. Keeps the conversation's own time instead."""
        if not self.enabled:
            return end_timestamp
        try:
            days = getattr(context, "game_days", None) if context is not None else None
            fixed, from_load = conv_resume.end_time(end_timestamp, days, bool(request.get(conv_resume.KEY_LOAD_END)))
            if from_load:
                logger.log(23, f"Living World: the conversation was ended by a save load (game day {end_timestamp});"
                               f" it closes at its own time, game day {fixed}")
            return fixed
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check the end time; using the game's")
            return end_timestamp

    def _resume_conversation(self, context: Any) -> None:
        """Link this conversation to the one the loaded save was in, and copy that one's lines when its own
        memories cannot be seen from this save (see continuity/resume.py)."""
        old, self._resume_request = self._resume_request, None
        if old is None or self.conv_id is None:
            return
        player = context.npcs_in_conversation.get_player_character()
        player_id = self._npc_ids.get(player.ref_id) if player else None
        try:
            with self.store.transaction() as db:
                plan = conv_resume.plan(db, old, self.conv_id, set(self._present), player_id, context.game_days)
                if plan.skipped:
                    logger.log(23, f"Living World: conversation {old} from the loaded save is not picked back up:"
                                   f" {plan.skipped}")
                    return
                db.execute("SAVEPOINT lw_resume")
                try:
                    copied = conv_resume.apply(db, self.conv_id, plan)
                    db.execute("RELEASE lw_resume")
                except sqlite3.IntegrityError as e:
                    db.execute("ROLLBACK TO lw_resume")
                    db.execute("RELEASE lw_resume")
                    logger.log(23, f"Living World: the earlier lines could not be carried over ({e}); shown only")
                    plan.copy = False   # e.g. a voice rebound since: show the lines, do not copy them
                    copied = conv_resume.apply(db, self.conv_id, plan)
            how = f"{copied} line(s) carried over" if copied else "its lines shown, not copied (already remembered)"
            logger.log(23, f"Living World: conversation {self.conv_id} picks conversation {old} back up after the"
                           f" save load ({how})")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not pick the conversation back up; starting it fresh")

    @_never_raises
    def conversation_starting(self, world_id: str, context: Any) -> None:
        """Called before Mantella reads the start request. Mantella builds the first prompt while it
        reads the request, so the conversation row is opened on first need (see ``_ensure_open``)."""
        if self.conv_id is not None:
            self._close(None)
        self.store = self._store_for(world_id)
        self._world_id = world_id
        self._context = context
        self._pending = True
        self._attire_now = {}
        self._scenes_now = []
        self._scene_records = []
        self._moods_shown = {}
        self._moods_to_send = {}
        self._face_to_send = None
        self._territory_do = []
        self._guard_sent = set()
        self._guard_names_sent = {}
        self._identity_notes = []
        self._identity_told = set()
        self._place_notes = []
        self._place_people = None
        self._place_told = set()
        self._place_pending = None
        self._place_hud = []
        self._squad_notes = []
        self._squad_seen = None
        self._floor = party.Floor()
        self._attribution_notes = []   # dialogue/attribution.py: corrections, each private to one NPC
        self._last_npc_speaker = None
        self._held_actions = {}
        self._player_said = None
        self._help_offered = False
        self._npc_last = None
        self._hints_to_send = []
        self._watch_sent = None
        self._duty_hud_sent = None
        self._lead_ask = None
        self._lead_learned = set()
        self._speech = SpeechLayer(speech_audit.path_for(self.store.path), hearing_notes=self.hearing) if self.speech else None
        self._speech_words()   # load (and on first run, create) data/livingworld/speech/words.txt
        self._trips = trips.TripPlanner(here=str(getattr(context, "location", "") or "")) if self.trips else None
        self._undress = undress_words.UndressPlanner() if self.undress_prompt else None
        self._cavalry = cavalry_orders.CavalryVoice() if self.cavalry_voice else None
        self._desk = side_jobs.Desk() if self.side_jobs else None
        if self.governance:
            from livingworld.governance import words as gov_words
            self._gov_desk = gov_words.Desk()
        else:
            self._gov_desk = None
        self._gov_give_ledger = False
        self._touch = touch_consent.Desk() if self.touch else None
        self._surrender_pending = set()   # survivors in this conversation who have not agreed to follow yet
        self._surrender_done = set()      # ...and those who have (Follow fired)
        self._surrender_all = set()       # every survivor here: "come with me" / "go home" and her yes
        self._surrender_sent = set()      # ...sent off (Unfollow fired)

    @_never_raises
    def conversation_started(self, world_id: str, context: Any) -> None:
        if context is not self._context:
            self.conversation_starting(world_id, context)
        self._ensure_open()

    def _ensure_open(self) -> None:
        if not self._pending:
            return
        self._pending = False
        context = self._context
        npcs = context.npcs_in_conversation
        kind = "player" if npcs.contains_player_character() else "radiant"
        self.conv_id = ConversationLog(self.store).open(context.location, kind, context.game_days)
        self._overhear.start(self.conv_id)
        self._npc_ids.clear()
        self._present.clear()
        self._sync(context)
        self._resume_conversation(context)
        self._side_jobs_started(context)
        self._personality_started(context)
        self._initiative_started(context)
        logger.log(23, f"Living World: conversation {self.conv_id} started in {context.location}"
                       f" at game day {context.game_days:.2f} with {', '.join(npcs.get_all_names())}")

    @_never_raises
    def participants_changed(self, context: Any) -> None:
        if self.conv_id is not None and context is self._context:
            self._sync(context)
            try:
                self._scenes.participants_changed(context, self.conv_id)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not update the social scene; carrying on")

    @_never_raises
    def npc_line(self, sentence: Any, context: Any) -> None:
        if self.conv_id is not None and getattr(sentence, "actions", None):
            self._task_actions(sentence, context)
        if self.conv_id is None or sentence.is_narration or sentence.is_system_generated_sentence:
            return
        text = (sentence.text or "").strip()
        if not text:
            return
        speaker = sentence.speaker
        npc_id = self._npc_ids.get(speaker.ref_id) or self._register(speaker, context.game_days)
        addressee = self._addressee(text, speaker, context)
        self._check_attributions(text, speaker, context)
        utt_id = None
        try:
            utt_id = ConversationLog(self.store).append(self.conv_id, npc_id, text, speaker.tts_voice_model, context.game_days,
                                                        addressee)
        except sqlite3.IntegrityError as e:
            # the schema refuses a line whose voice differs from the speaker's bound voice
            self.errors += 1
            logger.error(f"Living World: line by {speaker.name} not stored: {e}")
        if utt_id is not None:
            self._overheard(utt_id, npc_id, speaker.name, text, context)
        if self.leads and self._lead_ask:
            skip = [c.name for c in context.npcs_in_conversation.get_all_characters()]
            self._learn_leads(player_leads.from_reply(self._lead_ask, text, skip), context.game_days)
        if self.task_words and context is self._context:
            self._agree_in_words(sentence, npc_id, text)
        if self.personality is not None:
            self._personality_heard(npc_id, text, context)
        if self.squad:
            self._squad_npc(npc_id, text, context)
        if self.grounding and context is self._context:
            self._ground_line(npc_id, speaker.name, text, utt_id, context)
        self._npc_last = text
        self._last_npc_speaker = speaker.name
        self._initiative_line(npc_id, text)
        if self._speech is not None:
            self._speech.heard_line(text)

    @_never_raises
    def player_line(self, text: str, context: Any) -> None:
        if self.conv_id is None or not text or not text.strip():
            return
        player = context.npcs_in_conversation.get_player_character()
        if not player:
            return
        npc_id = self._npc_ids.get(player.ref_id) or self._register(player, context.game_days)
        hidden = debug_lines.is_debug(text)      # a test command: run it below, but nobody remembers it
        if self._speech is not None and not hidden:
            text = self._speech.heard_as(text)   # what the NPCs heard (the raw transcript is in the speech audit log)
        command = debug_lines.command_text(text) or text   # misheard "the bug guard re-in-state" -> "debug guard reinstate"
        if command != text:
            logger.log(23, f"Living World: heard '{text.strip()}' as the test command '{command}'")
        if not hidden:
            utt_id = ConversationLog(self.store).append(self.conv_id, npc_id, text.strip(), None, context.game_days,
                                                        self._addressee(text, player, context))
            self._player_said = text.strip()
            self._overheard(utt_id, npc_id, player.name, text.strip(), context)
            self._initiative_answered()
        if self._cavalry is not None and not hidden:
            orders = self._cavalry.heard(text)
            if orders:
                logger.log(23, "Living World cavalry: heard the order "
                           + ", then ".join(cavalry_orders.NAMES[o] for o in orders))
        if self.task_words and not hidden:
            self._help_offered = task_words.player_offers(text, self._npc_last)
        if self.leads and not hidden:
            self._lead_ask = None
            self._lead_learned = set()
            if hearing.is_question(text) and not player_leads.shortcut(text):
                self._lead_ask = text.strip()
                names = [c.name for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
                self._learn_leads(player_leads.from_player(text, names), context.game_days)
        if self.face_test:
            face = face_test.parse(command)
            if face is not None:
                names = [c.name for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
                self._face_to_send = face_test.wire(face_test.target(command, names), *face)
                logger.log(23, f"Living World: face test command, sending '{self._face_to_send}' with the next line")
        if self.personality is not None:
            present = {self._npc_ids.get(c.ref_id) or self._register(c, context.game_days): c.name
                       for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character}
            with self.store.transaction() as db:
                result = self.personality.debug(db, command, present, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World personality test command: {result}")
        if self.guard and not hidden:
            scene = self._guard_scene()
            if scene is not None and self._guard_for(self.store).player_spoke(scene):
                logger.log(23, "Living World guard: the player answered someone who came over on shift")
        if self.guard_debug:
            scene = self._guard_scene()
            result = self._guard_for(self.store).debug(command, scene) if scene else None
            if result:
                logger.log(23, f"Living World guard test command: {result}")
        if self.squad and not hidden:
            self._squad_player(text.strip(), npc_id, context)
        if self.lordship_debug and hidden:
            with self.store.transaction() as db:
                result = lordship_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World lordship test command: {result}")
        if self.territory_debug and hidden:
            with self.store.transaction() as db:
                result = territory_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World territory test command: {result}")
            order = territory_debug.game_order(command)
            if order:
                self._territory_do.append(order)
        if self.wardens_debug and hidden:
            with self.store.transaction() as db:
                result = wardens_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World Wardens test command: {result}")
        if self.company_debug and hidden:
            from livingworld.company import debug as company_debug
            with self.store.reading() as db:
                result = company_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World company test command: {result}")
        if self.governance_debug and hidden:
            from livingworld.governance import debug as governance_debug
            with self.store.transaction() as db:
                result = governance_debug.run(db, command, npc_id, context.game_days)
            if result:
                if "appoint" in command.lower() and result.endswith("active"):
                    self._gov_give_ledger = True
                logger.log(23, f"Living World court test command: {result}")
        if self.intel_debug and hidden:
            with self.store.transaction() as db:
                result = intel_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World intel test command: {result}")
        if self.courier_debug and hidden:
            from livingworld.courier import debug as courier_debug
            with self.store.transaction() as db:
                result = courier_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World courier test command: {result}")
        if self.crisis_debug and hidden:
            from livingworld.crisis import debug as crisis_debug
            with self.store.transaction() as db:
                result = crisis_debug.run(db, command, npc_id, context.game_days)
            if result:
                logger.log(23, f"Living World crisis test command: {result}")
        if self.diplomacy_debug and hidden:
            present_ids = [self._npc_ids.get(c.ref_id) or self._register(c, context.game_days)
                           for c in context.npcs_in_conversation.get_all_characters()]
            with self.store.transaction() as db:
                result = diplomacy_debug.run(db, command, npc_id, context.game_days, present_ids,
                                             getattr(context, "location", None), self.conv_id)
            if result:
                logger.log(23, f"Living World diplomacy test command: {result}")

    @_never_raises
    def conversation_ended(self, game_days: float | None, context: Any | None = None) -> None:
        if self._tone_state is not None:
            self._tone_state.clear()     # a picked tone lasts one conversation
            if self._live_voice is not None:
                self._live_voice.flush()
        if self.conv_id is None:
            return
        if game_days is None and context is not None:
            game_days = context.game_days
        if self.guard and self.store is not None:
            try:
                scene = self._guard_scene()
                if scene is not None:
                    self._guard_for(self.store).ended(scene)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not file the written guard report; carrying on")
        if self.squad and self.store is not None:
            self._squad_end(game_days)
        try:
            self._scenes.conversation_closed(game_days if game_days is not None else
                                             getattr(context or self._context, "game_days", None))
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not close the social scene; carrying on")
        self._log_conversation_cost()
        self._initiative_closed(game_days)
        self._close(game_days)

    def _log_conversation_cost(self) -> None:
        """One log line with what this conversation's AI calls cost so far (AI cost logging)."""
        if not llm_usage.enabled() or self.store is None or self.conv_id is None:
            return
        try:
            with self.store.reading() as db:
                calls, cost, tokens = db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(cost_usd), 0), COALESCE(SUM(COALESCE(prompt_tokens, 0)"
                    " + COALESCE(completion_tokens, 0)), 0) FROM llm_request WHERE conv_id = ?",
                    (self.conv_id,)).fetchone()
            if calls:
                logger.log(23, f"Living World: conversation {self.conv_id} AI cost ${cost:.4f} ({calls} calls,"
                               f" {tokens} tokens). {llm_usage.LEDGER.session_line()}")
        except Exception:
            logger.debug("Living World: could not sum the conversation's AI cost", exc_info=True)

    # ---- Mantella's own summaries roll back with the save (memory/summary_timeline.py) ----
    def _summary_gt(self, store: WorldStore, game_days: float | None) -> float:
        if game_days is not None:
            return float(game_days)
        if self._context is not None and getattr(self._context, "game_days", None) is not None:
            return float(self._context.game_days)
        return float(store.scalar("SELECT COALESCE(MAX(game_time), 0) FROM world_event") or 0.0)

    @_never_raises
    def summary_written(self, world_id: str, folder: str, text: str, game_days: float | None) -> None:
        """Mantella appended ``text`` to the summary file in ``folder``."""
        if not self.summary_rollback or not text.strip():
            return
        store = self._store_for(world_id)
        gt = self._summary_gt(store, game_days)
        timeline = store.active_timeline_id()
        with store.transaction() as db:
            summary_timeline.note_lines(db, timeline, folder, text, gt)

    @_never_raises
    def summary_file_started(self, world_id: str, folder: str, number: int, game_days: float | None) -> None:
        """A resummary started ``<name>_summary_<number>.txt`` in ``folder``."""
        if not self.summary_rollback:
            return
        store = self._store_for(world_id)
        gt = self._summary_gt(store, game_days)
        timeline = store.active_timeline_id()
        with store.transaction() as db:
            summary_timeline.note_file(db, timeline, folder, number, gt)

    @_never_raises
    def summary_lines(self, world_id: str, folder: str, lines: list[str]) -> list[str] | None:
        """The summary lines the current save may see (None: no change)."""
        if not self.summary_rollback:
            return None
        with self._store_for(world_id).reading() as db:
            kept = summary_timeline.visible_lines(db, folder, lines)
        if len(kept) != len(lines):
            logger.log(23, f"Living World: left out {len(lines) - len(kept)} summary line(s) in {folder} written"
                           f" after this save")
        return kept

    @_never_raises
    def summary_file_number(self, world_id: str, folder: str, numbers: list[int]) -> int | None:
        """The newest summary file the current save may see (None: no change)."""
        if not self.summary_rollback or not numbers:
            return None
        with self._store_for(world_id).reading() as db:
            return summary_timeline.visible_file(db, folder, numbers)

    @_never_raises
    def recall_text(self, characters: list[Any], world_id: str) -> str:
        """The recalled facts and memories for each NPC, each block holding only that NPC's rows."""
        if self._context is None or self._store_for(world_id) is not self.store:
            return ""
        self._ensure_open()
        store = self.store
        now = self._context.game_days
        player = self._context.npcs_in_conversation.get_player_character()
        player_id = (self._npc_ids.get(player.ref_id) or self._register(player, now)) if player else None
        present = {}
        for c in self._context.npcs_in_conversation.get_all_characters():
            present[self._npc_ids.get(c.ref_id) or self._register(c, now)] = c.name
        self._refresh_social(now, list(present), player_id)
        self._refresh_guard()   # before work upkeep, which would expire duties without the reprimand
        self._refresh_work(now)
        self._refresh_lordship(now)
        self._refresh_territory(now)
        self._refresh_wardens(now)
        self._refresh_intel(now)
        self._refresh_governance(now)
        self._refresh_diplomacy(now, list(present))
        self._refresh_evidence(now)
        self._refresh_courier(now, list(present))
        self._refresh_crisis(now, list(present))
        scene = self._scene(player_id, player.name if player else "the player", list(present))
        blocks = []
        for character in characters:
            if character.is_player_character:
                continue
            npc_id = self._npc_ids.get(character.ref_id) or self._register(character, now)
            key = (self.conv_id, npc_id)
            recall = self._prepared_recall(npc_id, now, player_id, list(present), key not in self._rehearsed)
            self._rehearsed.add(key)
            self._last_recall[npc_id] = (recall.know_ids, recall.mem_ids)
            text = recall.text()
            fog_lines: list[str] = []
            if self._fog_active() and player is not None and player_id is not None:
                player_p = fog_names.Person(player_id, player.name)
                me = self._fog_person(character)
                with store.reading() as db:
                    text = fog_names.hide_player_name(db, npc_id, player_p, text)
                    fog_lines = fog_names.prompt_lines(db, me, player_p)
            if text:
                blocks.append(text)
            history = self._shared_history_block(npc_id, character.name, present, now)
            if history:
                if self._fog_active() and player is not None and player_id is not None:
                    with store.reading() as db:
                        history = fog_names.hide_player_name(db, npc_id, fog_names.Person(player_id, player.name), history)
                blocks.append(history)
            if fog_lines:
                blocks.append(f"Names, for {character.name}:\n" + "\n".join(f"- {line}" for line in fog_lines))
            noticed = self._noticed(npc_id, character.name, now, present, player_id,
                                    player.name if player is not None else None)
            if noticed:
                blocks.append(f"What {character.name} notices right now:\n" + "\n".join(f"- {line}" for line in noticed))
            body = self._body_lines(npc_id, character.name, now)
            if body:
                who = player.name if player is not None else "the player"
                blocks.append(f"What {character.name} noticed {who} doing just now (the game saw it happen; "
                              f"mention it only if it matters to {character.name}):\n"
                              + "\n".join(f"- {line}" for line in body))
            if self.mood_meter and player is not None:
                blocks.append("\n".join(moods.prompt_lines(character.name, self._carried_mood(npc_id, now))))
            heart = self._personality_lines(npc_id, player_id, player.name if player is not None else "the player", now)
            if heart:
                blocks.append(f"{character.name} in love and desire (her settled nature):\n"
                              + "\n".join(f"- {line}" for line in heart))
            work = self._work_lines(npc_id, character.name, scene)
            if work:
                blocks.append(f"Work on {character.name}'s mind:\n" + "\n".join(f"- {line}" for line in work))
            if self.diary:
                with store.reading() as db:
                    keeps_diary = diaries.is_keeper(db, npc_id, player_id)
                if keeps_diary:
                    blocks.append(f"{character.name} keeps a private diary and writes in it most evenings, about "
                                  f"their days and the people in them. They carry it or leave it at home, and "
                                  f"would be upset to find anyone had read it.")
            if self._touch is not None and player is not None:
                agreed = self._touch.prompt_lines(npc_id, character.name, player.name)
                if agreed:
                    blocks.append(f"Touch, and {character.name}:\n" + "\n".join(f"- {line}" for line in agreed))
            guard = self._guard_lines(npc_id, character.name)
            guard += self._fellow_guard_lines(npc_id, character.name, list(present))
            uni = self._uniform_lines(npc_id, character.name, player_id, player.name if player else "the player")
            if uni:
                guard = uni + guard
            if guard:
                blocks.append(f"The guard, and {character.name}:\n" + "\n".join(f"- {line}" for line in guard))
            party = self._squad_lines(npc_id, character.name)
            party += self._companion_lines(character, npc_id, party, player_id,
                                           player.name if player is not None else "the player")
            if party:
                blocks.append(f"The party, and {character.name}:\n" + "\n".join(f"- {line}" for line in party))
            cases = self._evidence_lines(npc_id, character.name, list(present), now)
            if cases:
                blocks.append(f"Investigations {character.name} is part of (what the evidence shows, not what anyone "
                              f"suspects):\n" + "\n".join(f"- {line}" for line in cases))
            charter = self._lordship_lines(npc_id, character.name, player_id,
                                           player.name if player is not None else "the player", now)
            if charter:
                blocks.append(f"The Plains Wardens' charter, and {character.name}:\n"
                              + "\n".join(f"- {line}" for line in charter))
            camps = self._territory_lines(npc_id, character.name, now)
            if camps:
                blocks.append(f"The camps and who holds them, and {character.name}:\n" + "\n".join(f"- {line}" for line in camps))
            wardens = self._wardens_lines(npc_id, character.name, list(present),
                                          player.name if player is not None else "the player")
            if wardens:
                blocks.append(f"The Plains Wardens' detachments, and {character.name} (secret; see who may hear it):\n"
                              + "\n".join(f"- {line}" for line in wardens))
            company = self._company_lines(npc_id, character.name, list(present),
                                          player.name if player is not None else "the player", now)
            if company:
                blocks.append(f"The Whiterun Company of the Plains Wardens, and {character.name} (only what "
                              f"{character.name} knows; never another man's private views):\n"
                              + "\n".join(f"- {line}" for line in company))
            speaks_up = self._initiative_brief(npc_id, character)
            if speaks_up:
                blocks.append(speaks_up)
            letters = self._courier_lines.get((self.conv_id, npc_id))
            if letters:
                blocks.append(f"Letters {character.name} sent the player by courier (your own correspondence):\n"
                              + "\n".join(f"- {line}" for line in letters))
            court = self._governance_lines(npc_id, character.name, player_id,
                                           player.name if player is not None else "the player", now)
            if court:
                blocks.append(f"The court's business at Dragonsreach, and {character.name} (from the court's records):\n"
                              + "\n".join(f"- {line}" for line in court))
            crisis = self._crisis_lines(npc_id, character.name, player.name if player is not None else "the player", now)
            if crisis:
                blocks.append(f"The Thalmor and Whiterun, and {character.name} (only what {character.name} knows or "
                              f"lived; never share another person's private part):\n" + "\n".join(f"- {line}" for line in crisis))
            intel = self._intel_lines(npc_id, list(present), player_id, now)
            if intel:
                blocks.append(f"Intelligence {character.name} holds for their network (confidential; see who may hear "
                              f"it):\n" + "\n".join(f"- {line}" for line in intel))
            enforce = self._enforce_lines(npc_id, now)
            if enforce:
                blocks.append(f"Warrants and orders, as {character.name} knows them (rules, not opinion):\n"
                              + "\n".join(f"- {line}" for line in enforce))
            law = self._legal_lines(npc_id, character, now)
            if law:
                blocks.append(f"The law, as {character.name} knows it:\n" + "\n".join(f"- {line}" for line in law))
            talks = self._diplomacy_lines(npc_id, character.name, player_id,
                                          player.name if player is not None else "the player", now)
            if talks:
                block = f"The war and the Thalmor: what {character.name} knows of the talks:\n" + "\n".join(
                    f"- {line}" for line in talks)
                if self._fog_active() and player is not None and player_id is not None:
                    with store.reading() as db:
                        block = fog_names.hide_player_name(db, npc_id, fog_names.Person(player_id, player.name), block)
                blocks.append(block)
        if self.place and player is not None:
            npcs = [c.name for c in characters if not c.is_player_character]
            where = place.prompt_lines(getattr(self._context, "location", ""),
                                       bool(getattr(self._context, "_Context__weather", "")))
            if npcs and where:
                who = npcs[0] if len(npcs) == 1 else "everyone here"
                blocks.append(f"Where {who} is right now:\n" + "\n".join(f"- {line}" for line in where))
        if self.grounding and player is not None:
            npcs = [c.name for c in characters if not c.is_player_character]
            if npcs:
                who = npcs[0] if len(npcs) == 1 else "everyone here"
                try:
                    started = time.perf_counter()
                    known = place_prompt.lines(str(getattr(self._context, "location", "") or ""), who)
                    took = (time.perf_counter() - started) * 1000.0
                    if took > 20:
                        logger.log(23, f"Living World grounding: listing nearby places took {took:.0f} ms")
                    blocks.append(f"Places, for {who}:\n" + "\n".join(f"- {line}" for line in known))
                except Exception:
                    self.errors += 1
                    logger.exception("Living World: could not list the real places nearby; leaving them out")
        if self.hearing and player is not None:
            npcs = [c.name for c in characters if not c.is_player_character]
            if npcs:
                rule = hearing.prompt_lines(npcs, player.name)
                blocks.append(f"Hearing {player.name}:\n" + "\n".join(f"- {line}" for line in rule))
        if self._speech is not None and self._speech.intents and player is not None:
            npcs = [c.name for c in characters if not c.is_player_character]
            rule = speech_vocab.prompt_lines(npcs, player.name)
            if rule:
                blocks.append(f"Words {player.name} uses:\n" + "\n".join(f"- {line}" for line in rule))
        if self.period_words and player is not None:
            line = self._speech_words().prompt_line()
            if line:
                blocks.append(f"Speaking like Skyrim:\n- {line}")
        if self.turn_back and player is not None:
            npcs = [c.name for c in characters if not c.is_player_character]
            if npcs:
                rule = turn_back.prompt_lines(npcs, player.name)
                blocks.append(f"Talking with {player.name}:\n" + "\n".join(f"- {line}" for line in rule))
        return "\n\n".join(blocks)

    @_never_raises
    def guard_notes(self, text: str, context: Any) -> list[str]:
        """Notes for the AI on the player's line: first orders just after enlisting, and what someone the player
        arrests does (G2f)."""
        squad: list[str] = []
        if self.squad and self.conv_id is not None and context is self._context and text and text.strip():
            try:
                player = context.npcs_in_conversation.get_player_character()
                if player is not None:   # read the words now if the player line has not been seen yet
                    self._squad_player(text.strip(), self._npc_ids.get(player.ref_id) or self._register(player, context.game_days),
                                       context)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not read squad words; carrying on")
        squad, self._squad_notes = self._squad_notes, []
        squad = squad + self._cavalry_notes(text, context)
        squad = squad + self._spatial_notes(text, context)
        squad = squad + self._topic_notes(text, context)
        squad = squad + self._wardens_notes(text, context)
        self._company_words(text, context)
        squad = squad + self._intel_notes(text, context)
        squad = squad + self._governance_notes(text, context)
        squad = squad + self._enforce_notes(text, context)
        if not self.guard or self.conv_id is None or context is not self._context or not text:
            return squad
        scene = self._guard_scene()
        return squad + (private_notes.reowned(self._guard_for(self.store).turn_notes(scene, text), self._ref_ids())
                        if scene else [])

    def _cavalry_notes(self, text: str, context: Any) -> list[str]:
        """A note for the dialogue model when the player's line gives the riders an order ("Mount up!")."""
        if self._cavalry is None or self.conv_id is None or context is not self._context or not text:
            return []
        try:
            if not debug_lines.is_debug(text):
                orders = self._cavalry.heard(text)   # the line may reach here before player_line
                if orders:
                    logger.log(23, "Living World cavalry: heard the order "
                               + ", then ".join(cavalry_orders.NAMES[o] for o in orders))
            return self._cavalry.take_notes()
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not read a cavalry order; carrying on")
            return []

    def _ref_ids(self) -> dict[int, Any]:
        """npc_id -> the game ref_id, for the NPCs registered in this conversation (private notes)."""
        return {npc_id: ref for ref, npc_id in self._npc_ids.items()}

    def _shared_history_block(self, npc_id: int, name: str, present: dict[int, str], now: float) -> str:
        """Who in the conversation this NPC has fought beside before (continuity/). Empty if nobody."""
        if self.store is None or not continuity_enabled():
            return ""
        try:
            with self.store.reading() as db:
                names = {i: identity_guard.guard_name(db, i) or n for i, n in present.items()}
                lines = continuity.shared_history(db, npc_id, names, now)
            return f"{name}'s history with the people here:\n" + "\n".join(f"- {l}" for l in lines) if lines else ""
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add shared history; leaving it out")
            return ""

    def _topic_notes(self, text: str, context: Any) -> list[str]:
        """When the player names a place, what each NPC here remembers of it that the prompt does not already hold."""
        if (self.store is None or self.conv_id is None or context is not self._context or not text
                or not continuity_enabled()):
            return []
        try:
            places = [m.name for m in fog_places.mentioned(text)]
            if not places:
                return []
            out: list[str] = []
            now = context.game_days
            player = context.npcs_in_conversation.get_player_character()
            pid = self._npc_ids.get(player.ref_id) if player is not None else None
            player_p = (fog_names.Person(pid, player.name) if self._fog_active() and pid is not None else None)
            with self.store.reading() as db:
                for c in context.npcs_in_conversation.get_all_characters():
                    npc_id = self._npc_ids.get(c.ref_id)
                    if c.is_player_character or npc_id is None:
                        continue
                    held = set(self._last_recall.get(npc_id, ([], []))[1])
                    held |= {m for (cv, n, m) in self._topic_told if cv == self.conv_id and n == npc_id}
                    lines, ids = continuity.topic_lines(db, npc_id, places, held, now)
                    for line, mem_id in zip(lines, ids):
                        self._topic_told.add((self.conv_id, npc_id, mem_id))
                        if player_p is not None:
                            line = fog_names.hide_player_name(db, npc_id, player_p, line)
                        out.append(private_notes.PrivateNote(
                            f"({c.name} also remembers, about {', '.join(places)}: {line})", c.ref_id))
            return out
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add place memories; carrying on")
            return []

    def _spatial_notes(self, text: str, context: Any) -> list[str]:
        """What the party ran into while someone had an assignment, told once to whoever gave it (spatial/)."""
        if (self.store is None or self.conv_id is None or context is not self._context or not text
                or not spatial_enabled()):
            return []
        try:
            out: list[str] = []
            now = context.game_days
            with self.store.transaction() as db:
                for c in context.npcs_in_conversation.get_all_characters():
                    npc_id = self._npc_ids.get(c.ref_id)
                    if c.is_player_character or npc_id is None:
                        continue
                    for note in spatial_service.notes_for(db, npc_id, now):
                        out.append(private_notes.PrivateNote(f"{self._squad_label(db, npc_id)}: {note}", c.ref_id))
            return out
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add field-report notes; carrying on")
            return []

    @_never_raises
    def asr_hud_keys(self, heard: str | None) -> dict[str, Any]:
        """Reply keys that show the game what the microphone recognition heard this turn, raw and
        unchanged (livingworld/dialogue/asr_hud.py), or {} when off or nothing came from the mic."""
        if not self.asr_hud or not heard:
            return {}
        return asr_hud.hud_keys(heard)

    # tone of voice (livingworld/voice/tone.py, live.py) -------------------------------------------------------
    def _tone_parts(self):
        """(ToneState, LiveVoice or None). The voice is only measured with the capture layer on (AUDIO_V2)."""
        from livingworld.voice.live import LiveVoice, ToneState
        if self._tone_state is None:
            self._tone_state = ToneState()
            from livingworld.audio import settings as audio_settings
            if audio_settings.enabled() and LivingWorld.start_workers:
                try:
                    self._live_voice = LiveVoice(audio_settings.audio_root(self.save_folder))
                    logger.log(23, "Living World: tone of voice is measured from the microphone")
                except Exception:
                    logger.exception("Living World: could not start the voice measurements; tone goes by words only")
            elif not audio_settings.enabled():
                logger.log(23, "Living World: tone wheel on, but the voice is not measured (MANTELLA_LW_AUDIO_V2 is off)")
        return self._tone_state, self._live_voice

    def tone_set(self, request: dict[str, Any]) -> dict[str, Any]:
        """The player picked a tone on the tone wheel. Handled outside the conversation lock (it arrives while a
        player input request waits for speech). The reply type is the harmless init-completed one, so any game
        script that sees the reply ignores it."""
        reply: dict[str, Any] = {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTTYPE_INITCOMPLETED}
        try:
            if not self.tone:
                return reply
            picked = voice_tone.normalize(str(request.get(voice_tone.KEY_TONE, "")))
            if picked is None:
                logger.warning(f"Living World: unknown tone '{request.get(voice_tone.KEY_TONE)}' from the tone wheel")
                return reply
            skill = request.get(voice_tone.KEY_SPEECH)
            try:
                skill = float(skill) if skill is not None else None
            except (TypeError, ValueError):
                skill = None
            state, _ = self._tone_parts()
            state.set(picked, skill)
            logger.log(23, f"Living World: tone picked: {picked}" + (f" (Speech {skill:.0f})" if skill is not None else ""))
            reply[voice_tone.KEY_TONE] = picked
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not take the tone wheel pick; carrying on")
        return reply

    @_never_raises
    def tone_notes(self, text: str, context: Any, from_mic: bool = True) -> list[str]:
        """Notes for the NPCs on how the player's last line sounded against the tone they picked."""
        if not self.tone or context is None or not text:
            return []
        state, voice = self._tone_parts()
        picked = state.current()
        player = context.npcs_in_conversation.get_player_character()
        player_name = player.name if player else "The player"
        reading = voice.reading_for(text) if (voice is not None and from_mic) else None
        cues = reading.cues if reading is not None else None
        notes: list[str] = []
        if picked:
            state.touch()
            if not from_mic:
                why = "typed, not spoken"
            elif voice is None:
                why = "voice measurement off"
            elif reading is None:
                why = "no measurement for this line"
            else:
                why = reading.why
            j = voice_tone.judge(picked, cues, state.speech_skill, why)
            notes.append(voice_tone.note_text(player_name, j))
            if voice_tone.hud_enabled():
                self._tone_hud.append(voice_tone.hud_line(j))
            logger.log(23, f"Living World tone: {picked} -> {j.verdict} (score {j.score}, cues "
                           f"{[c.key for c in (j.cues or [])]}{', ' + j.why_unmeasured if j.why_unmeasured else ''})")
        elif cues and voice_tone.unpicked_enabled():
            note = voice_tone.unpicked_note(player_name, cues)
            if note:
                notes.append(note)
                logger.log(23, f"Living World tone (none picked): {[c.key for c in cues]}")
        return notes

    def tone_hud_lines(self) -> list[str]:
        """In-game lines shown with the [Mic] lines this turn: the tone verdict, then any place-name prompt."""
        lines = (getattr(self, "_tone_hud", None) or []) + (getattr(self, "_place_hud", None) or [])
        self._tone_hud = []
        self._place_hud = []
        return lines

    @_never_raises
    def normalize_speech(self, text: str, context: Any, from_mic: bool = True) -> SpeechTurn | None:
        """The player's line, corrected from context, read for intent and checked for ambiguity
        (livingworld/speech). None when off, or for an empty line; Mantella then uses the raw text."""
        if self._speech is None or context is None or not text or not text.strip():
            return None
        chars = context.npcs_in_conversation.get_all_characters()
        player = context.npcs_in_conversation.get_player_character()
        people = [speech_norm.Person(c.name, {0: "male", 1: "female"}.get(getattr(c, "gender_raw", None)),
                                     getattr(c, "bio", "") or "") for c in chars if not c.is_player_character]
        ctx = speech_norm.SpeechContext(
            player_name=player.name if player else "The player", people=people,
            location=str(getattr(context, "location", "") or ""),
            leads=[l.name for l in self._current_leads()] if self.leads else [],
            objectives=self._speech_objectives(), terms=self._speech_terms(chars), from_mic=from_mic)
        signal = speech_quality.latest() if from_mic else None
        turn = self._speech.process(text, ctx, signal, {"conv_id": self.conv_id, "world": getattr(self, "_world_id", None),
                                                        "game_days": getattr(context, "game_days", None)})
        n = turn.normalized
        if n.changed:
            logger.log(23, f"Living World speech: heard '{n.raw}' as '{n.text}' (confidence {n.confidence}, "
                           + "; ".join(c.reason for c in n.applied()) + ")")
        if turn.verdict.clarify:
            logger.log(23, "Living World speech: asking the player to clarify: " + "; ".join(turn.verdict.reasons))
        return turn

    def _speech_objectives(self) -> list[str]:
        """Current objectives whose names help hear the player right: the guard duty in hand."""
        try:
            scene = self._guard_scene() if self.guard else None
            if scene is None or scene.player_id is None or not duty_hud.enabled():
                return []
            obj = duty_hud.objective_for(self.store, scene.player_id, scene.now)
            return [obj.text] if obj is not None and obj.text else []
        except Exception:
            return []

    @staticmethod
    def _speech_terms(chars: list) -> list[str]:
        """Worn items, weapons and spells of everyone in the conversation."""
        out: list[str] = []
        for c in chars:
            eq = getattr(c, "equipment", None)
            if eq is None:
                continue
            for slot in ("body", "head", "hands", "feet", "amulet", "righthand", "lefthand", "spells"):
                try:
                    item = eq.get_item(slot)
                except Exception:
                    item = None
                name = getattr(item, "name", None) if item is not None else None
                for n in (name if isinstance(name, list) else [name]):
                    if isinstance(n, str) and n.strip() and n not in out:
                        out.append(n.strip())
        return out[:40]

    @_never_raises
    def hearing_note(self, text: str, context: Any) -> str | None:
        """A narration note naming likely misheard words in the player's line, and who they mean by
        "the man I'm looking for" (leads), or None."""
        if context is None or not (self.hearing or self.leads):
            return None
        player = context.npcs_in_conversation.get_player_character()
        player_name = player.name if player else "The player"
        names = [c.name for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
        current = self._current_leads() if self.leads else []
        notes = []
        if self.hearing:
            notes.append(hearing.note_text(text, names, player_name, [l.name for l in current]))
        if self.leads:
            notes.append(player_leads.shortcut_note(text, current, player_name))
        note = " ".join(n for n in notes if n) or None
        if note:
            logger.log(23, f"Living World: {note}")
        return note

    def _current_leads(self) -> list[player_leads.Lead]:
        if self.store is None:
            return []
        with self.store.reading() as db:
            return player_leads.current(db)

    def _learn_leads(self, learned: list[player_leads.Learned], game_time: float) -> None:
        fresh = [l for l in learned if l.name.lower() not in self._lead_learned]
        if not fresh or self.store is None:
            return
        with self.store.transaction() as db:
            for lead in fresh:
                player_leads.remember(db, lead, game_time, self.conv_id)
                self._lead_learned.add(lead.name.lower())
                heard = f' (heard as "{lead.heard_as}")' if lead.heard_as else ""
                logger.log(23, f"Living World: new lead, {lead.kind} '{lead.name}'{heard}")

    def _social_for(self, store: WorldStore) -> SocialWorld:
        if id(store) not in self._social:
            self._social[id(store)] = SocialWorld(store)
        return self._social[id(store)]

    def _refresh_social(self, now: float, present: list[int], player_id: int | None = None) -> None:
        """Once per conversation, before the first prompt: seed, appraise and catch gossip up."""
        if self._social_refreshed == self.conv_id:
            return
        self._social_refreshed = self.conv_id
        try:
            result = self._social_for(self.store).refresh(now, present, player_id=player_id,
                                                          after_load=self._after_load)
            self._after_load = False
            self._hints_to_send = list(result.hints)
            if result.hints:
                logger.log(23, f"Living World hints: {' | '.join(result.hints)}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not bring gossip up to date; carrying on without it")

    # ---- tasks and shared work (livingworld/work) ----
    def _work_for(self, store: WorldStore) -> Work:
        if id(store) not in self._work:
            self._work[id(store)] = Work(store)
        return self._work[id(store)]

    def _scene(self, player_id: int | None, player_name: str, present: list[int]) -> WorkScene:
        context = self._context
        hour = getattr(context, "ingame_time", None)
        weather = getattr(context, "_Context__weather", None)   # Mantella keeps it private; read only
        return WorkScene(context.game_days, int(hour) if hour is not None else int((context.game_days % 1) * 24),
                         weather or None, player_id, player_name, present)

    def _refresh_work(self, now: float) -> None:
        """Once per conversation, before the first prompt: open needs, expire deadlines, pause outdoor work."""
        if not self.tasks or self._work_refreshed == self.conv_id:
            return
        self._work_refreshed = self.conv_id
        try:
            scene = self._scene(None, "", [])
            result = self._work_for(self.store).refresh(now, scene.hour, scene.weather)
            if result.opened or result.expired or result.lapsed:
                logger.log(23, f"Living World work: opened {result.opened}, expired {result.expired}, "
                               f"lapsed {result.lapsed}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not bring tasks up to date; carrying on without them")

    def _work_lines(self, npc_id: int, name: str, scene: WorkScene) -> list[str]:
        if not self.tasks:
            return []
        try:
            return self._work_for(self.store).lines_for(npc_id, name, scene)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add task lines; leaving them out")
            return []

    def _player_scene(self) -> WorkScene | None:
        context = self._context
        if context is None:
            return None
        now = context.game_days
        player = context.npcs_in_conversation.get_player_character()
        player_id = (self._npc_ids.get(player.ref_id) or self._register(player, now)) if player else None
        present = [self._npc_ids.get(c.ref_id) or self._register(c, now)
                   for c in context.npcs_in_conversation.get_all_characters()]
        return self._scene(player_id, player.name if player else "the player", present)

    def _task_actions(self, sentence: Any, context: Any) -> None:
        if not self.tasks or context is not self._context:
            return
        wanted = [a for a in sentence.actions if isinstance(a, dict) and a.get("identifier") in TASK_ACTIONS]
        if not wanted:
            return
        scene = self._player_scene()
        for action in wanted:
            # the giver: the NPC named in the call (advanced actions), else the speaker
            source = (action.get("arguments") or {}).get("source")
            name = source[0] if isinstance(source, list) and source else source
            who = next((c for c in context.npcs_in_conversation.get_all_characters()
                        if name and c.name.lower() == str(name).lower()), sentence.speaker)
            if who.is_player_character:
                continue
            npc_id = self._npc_ids.get(who.ref_id) or self._register(who, scene.now)
            result = self._work_for(self.store).action(action["identifier"], npc_id, scene)
            logger.log(23, f"Living World work: {who.name} {action['identifier']}: {result}")

    def _agree_in_words(self, sentence: Any, npc_id: int, text: str) -> None:
        """The player offered help and the NPC took it up in words only: record the task as agreed."""
        if not self._help_offered:
            return
        self._help_offered = False          # only the first NPC sentence after the offer answers it
        if any(isinstance(a, dict) and a.get("identifier") == TASK_AGREE for a in (sentence.actions or [])):
            return                          # the AI called AgreeTask itself
        if not task_words.npc_takes_it_up(text):
            return
        try:
            work = self._work_for(self.store)
            scene = self._player_scene()
            task = work.offered_here(npc_id, scene.now if scene else None)
            if task is None:
                return
            result = work.action(TASK_AGREE, npc_id, scene) if scene else None
            logger.log(23, f"Living World work: {sentence.speaker.name} took up the player's offer in words: {result}")
            if result and "accepted" in result:
                self._hints_to_send.append(f"Agreed with {sentence.speaker.name.split(' ')[0]}: {task.title}.")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not record a task agreed in words; carrying on")

    # ---- guard careers (livingworld/guard) ----
    def _guard_for(self, store: WorldStore) -> Guard:
        if id(store) not in self._guard:
            self._guard[id(store)] = Guard(store)
        return self._guard[id(store)]

    def _guard_scene(self) -> GuardScene | None:
        scene = self._player_scene()
        if scene is None:
            return None
        facts = {}
        for c in self._context.npcs_in_conversation.get_all_characters():
            f = self._guard_facts.get(c.ref_id)
            if f is not None:
                facts[self._npc_ids.get(c.ref_id) or self._register(c, scene.now)] = f
        location = getattr(self._context, "location", None)
        uniform_org = None
        if uniform.enabled() and scene.player_id is not None:
            mine = self._attire_now.get(scene.player_id)
            worn = uniform.uniform_for(mine.body if mine and mine.covered else None, location)
            uniform_org = worn.org if worn is not None else None
        return GuardScene(scene.now, scene.player_id, scene.player_name, scene.present, location, facts,
                          self._thane_of, self._player_said, uniform_org)

    def _refresh_guard(self) -> None:
        """Once per conversation: missed duties, probation, and whether the player is at their post."""
        if not self.guard or self._guard_refreshed == self.conv_id:
            return
        self._guard_refreshed = self.conv_id
        try:
            scene = self._guard_scene()
            result = self._guard_for(self.store).refresh(scene) if scene else {}
            if any(result.values()):
                logger.log(23, f"Living World guard upkeep: {result}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: guard upkeep failed; carrying on")

    def _uniform_lines(self, npc_id: int, name: str, player_id: int | None, player_name: str) -> list[str]:
        """The player is in a guard's or soldier's uniform: what this NPC takes them for and how they feel about
        that force (guard/uniform.py)."""
        if not self.guard or not uniform.enabled() or player_id is None or npc_id == player_id:
            return []
        try:
            mine = self._attire_now.get(player_id)
            location = getattr(self._context, "location", None)
            u = uniform.uniform_for(mine.body if mine and mine.covered else None, location)
            if u is None:
                return []
            from livingworld.guard import profiles as guard_profiles, store as guard_store
            with self.store.reading() as db:
                if is_child(db, npc_id):
                    return []
                row = db.execute("SELECT race FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
                svc = guard_store.current(db, player_id)
                serves = bool(u.org and svc is not None and svc.org_key == u.org
                              and svc.status in ("probation", "active"))
                prof = guard_profiles.get(db, npc_id)
                member = prof is not None and prof.org_key == u.org
                if serves and member:
                    return []          # a fellow guard: the guard lines say all of it
                if not member and u.org is None and u.city_guard:
                    f = self._guard_facts.get(next((c.ref_id for c in self._context.npcs_in_conversation
                                                    .get_all_characters() if self._npc_ids.get(c.ref_id) == npc_id), None))
                    member = bool(f and f.is_guard and uniform.hold_of(location) == u.hold)
                rel = db.execute("SELECT familiarity FROM v_relationship WHERE from_id = ? AND to_id = ?",
                                 (npc_id, player_id)).fetchone()
                knows = bool(rel and rel[0] >= 0.1)
                reg = uniform.regard(db, npc_id, player_id)
                former = bool(member and u.org and guard_store.ended(db, player_id, u.org) is not None)
            att = uniform.attitude(u, name, row[0] if row else None, location)
            me = next((c for c in self._context.npcs_in_conversation.get_all_characters()
                       if self._npc_ids.get(c.ref_id) == npc_id), None)
            in_on_it = bool(not serves and me is not None and uniform.in_on_it_enabled() and self.is_companion(me))
            return uniform.lines(name, player_name, u, serves=serves, is_member=member, knows_player=knows,
                                 att=att, reg=reg, former=former, in_on_it=in_on_it)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add uniform lines; leaving them out")
            return []

    # ---- temporary squads (livingworld/squad) ----
    def _squad_people(self, context: Any) -> dict[int, list[str]]:
        """Everyone in the conversation but the player: npc_id -> the names they go by."""
        out: dict[int, list[str]] = {}
        with self.store.reading() as db:
            for c in context.npcs_in_conversation.get_all_characters():
                npc_id = self._npc_ids.get(c.ref_id)
                if c.is_player_character or npc_id is None:
                    continue
                given = identity_guard.guard_name(db, npc_id)
                out[npc_id] = [c.name] + ([given] if given else [])
        return out

    def _squad_label(self, db, npc_id: int) -> str:
        row = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
        return identity_guard.guard_name(db, npc_id) or (row[0] if row else "someone")

    def _squad_player(self, text: str, player_id: int, context: Any) -> None:
        """The player's line: asking people to come along, dismissing them, or setting the formation."""
        if self.store is None or self.conv_id is None or self._squad_seen == (self.conv_id, text):
            return
        self._squad_seen = (self.conv_id, text)
        asks, dismisses, formation = squad_words.asks_to_come(text), squad_words.dismisses(text), squad_words.formation_in(text)
        if not (asks or dismisses or formation):
            return
        people = self._squad_people(context)
        now = context.game_days
        with self.store.transaction() as db:
            leader = self._squad_label(db, player_id)
            if dismisses:
                live = squad_service.active_squad(db, player_id)
                mine = {i: n for i, n in people.items() if live is not None and squad_service.squad_of(db, i) == live}
                named = squad_words.named_in(text, people)
                if named and not set(named) & set(mine):
                    return   # "Hrolf, stand down" to someone who is not in the party: nobody else leaves
                who = [i for i in named if i in mine] or None   # nobody named (or a group): the whole party
                for npc_id in squad_service.dismiss(db, player_id, who, now):
                    self._squad_notes.append(f"{self._squad_label(db, npc_id)} has been dismissed from {leader}'s party.")
            elif asks:
                for npc_id in squad_service.ask(db, player_id, squad_words.targets(text, people), now, formation):
                    self._squad_notes += squad_words.member_lines(self._squad_label(db, npc_id), leader, "loose", [], "asked")
            if formation and squad_service.set_formation(db, player_id, formation):
                self._squad_notes.append(f"{leader}'s party now keeps {squad_words.formation_text(formation)}.")

    def _squad_npc(self, npc_id: int, text: str, context: Any) -> None:
        """An asked NPC's reply: yes joins them, no sends them back; anything else leaves the ask open."""
        if self.store is None or self.conv_id is None:
            return
        answer = squad_words.answer_in(text)
        if answer is None:
            return
        with self.store.transaction() as db:
            squad_service.answer(db, npc_id, answer, context.game_days)

    def _squad_end(self, game_days: float | None) -> None:
        """The conversation that holds the party ended, so the party ends with it."""
        try:
            with self.store.transaction() as db:
                row = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
                if row is not None:
                    squad_service.conversation_ended(db, row[0], self._summary_gt(self.store, game_days))
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not close the party at the end of the conversation; carrying on")

    # ---- territorial lordship (livingworld/lordship) ----
    def _refresh_lordship(self, now: float) -> None:
        """Once per conversation: run every monthly charter reckoning that has fallen due."""
        if not self.lordship or self.store is None or self._lordship_refreshed == self.conv_id:
            return
        self._lordship_refreshed = self.conv_id
        try:
            with self.store.transaction() as db:
                result = lordship_reckoning.catch_up(db, now)
            if result.periods:
                logger.log(23, f"Living World lordship: reckoned {result.periods} month(s), paid {result.paid} gold"
                               f"{'; ' + '; '.join(result.moves) if result.moves else ''}; charter {result.status}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: lordship reckoning failed; carrying on")

    # ---- territory (livingworld/territory) ----
    def _territory_records(self, raw: list[str]) -> None:
        """The game's ``territory`` records: who holds which camp, garrison posts, and who saw it."""
        result = territory_ingest.ingest(self.store, PerceptionPipeline(self.store).identities, raw)
        if result.applied or result.skipped:
            logger.log(23, f"Living World territory: {result.applied} record(s) stored, {result.duplicate} repeated,"
                           f" {result.skipped} skipped")

    def _refresh_territory(self, now: float) -> None:
        """Once per conversation: let news of a change reach the people it would reach by now."""
        if not self.territory or self.store is None or self._territory_refreshed == self.conv_id:
            return
        self._territory_refreshed = self.conv_id
        try:
            with self.store.transaction() as db:
                told = territory_gossip.spread(db, now)
            if told:
                logger.log(23, f"Living World territory: news of the camps reached {told} more people")
        except Exception:
            self.errors += 1
            logger.exception("Living World: territory news failed; carrying on")

    def _territory_lines(self, npc_id: int, name: str, now: float) -> list[str]:
        """What this person knows (and how they know it) about the camps; nothing for anyone who knows nothing."""
        if not self.territory or self.store is None:
            return []
        try:
            with self.store.reading() as db:
                return territory_prompts.lines(db, npc_id, name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: territory prompt lines failed; carrying on")
            return []

    # ---- investigations (livingworld/evidence) ----
    def _refresh_evidence(self, now: float) -> None:
        """Once per conversation: review investigations whose time has run out (nothing runs between talks)."""
        if not self.evidence or self.store is None or self._evidence_refreshed == self.conv_id:
            return
        self._evidence_refreshed = self.conv_id
        try:
            with self.store.transaction() as db:
                done = evidence_review.catch_up(db, now)
            for matter_id, status in done:
                logger.log(23, f"Living World evidence: matter {matter_id} reviewed: {status}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: evidence review failed; carrying on")

    def _evidence_lines(self, npc_id: int, name: str, present: list[int], now: float) -> list[str]:
        """The matters this NPC is part of: for an investigator, what is supported and what is missing."""
        if not self.evidence or self.store is None:
            return []
        try:
            with self.store.reading() as db:
                return evidence_prompts.lines_for(db, npc_id, name, present, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: evidence prompt lines failed; carrying on")
            return []

    # ---- diplomacy (livingworld/diplomacy) ----
    def _refresh_diplomacy(self, now: float, present: list[int]) -> None:
        """Once per conversation: seed figures who are here, court gossip, overdue promises, couriers, meetings."""
        if not self.diplomacy or self.store is None or self._diplomacy_refreshed == self.conv_id:
            return
        self._diplomacy_refreshed = self.conv_id
        try:
            from livingworld.social.world import gossip_enabled
            with self.store.transaction() as db:
                result = diplomacy_catchup.run(db, now, present, getattr(self._context, "location", None),
                                               self.conv_id, gossip=gossip_enabled())
            if result.any():
                logger.log(23, f"Living World diplomacy: {result}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: diplomacy catch-up failed; carrying on")

    def _diplomacy_lines(self, npc_id: int, name: str, player_id: int | None, player_name: str, now: float) -> list[str]:
        """What this NPC knows of the talks: their convictions, what they said, promises, invitations, news."""
        if not self.diplomacy or self.store is None:
            return []
        try:
            with self.store.reading() as db:
                return diplomacy_prompts.lines_for(db, npc_id, name, player_id, player_name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: diplomacy prompt lines failed; carrying on")
            return []

    # ---- bounty, arrest and lawful hostility (livingworld/enforce, E1) ----
    def _enforce_people(self, characters: Any) -> list:
        """The conversation's people for the enforcement gate: names, ids, follower and guard facts."""
        from livingworld.enforce.gate import Person
        now = self._context.game_days if self._context is not None else 0.0
        out = []
        for c in characters.get_all_characters():
            npc_id = self._npc_ids.get(c.ref_id) or self._register(c, now)
            facts = self._guard_facts.get(c.ref_id)
            out.append(Person(c.name, npc_id, bool(c.is_player_character), bool(self._followers.get(c.ref_id)),
                              bool(facts and facts.is_guard), facts.crime_faction if facts else None,
                              facts.crime_plugin if facts else None))
        return out

    def _enforce_gate(self, actions: list, messages: Any, characters: Any) -> list:
        """Mantella's Attack / ReportCrime / AbsolveCrime calls, judged and audited (enforce/gate.py)."""
        if self.store is None or self._context is None:
            return actions
        try:
            from livingworld.dialogue.group import last_user_text
            from livingworld.enforce import gate as enforce_gate
            from livingworld.law import code as law_code
            people = self._enforce_people(characters)
            with self.store.transaction() as db:
                kept, said = enforce_gate.judge(db, actions, people, now=self._context.game_days, conv_id=self.conv_id,
                                                hold=law_code.hold_of(getattr(self._context, "location", None)),
                                                player_text=last_user_text(messages) or "")
            for line in said:
                logger.log(23, f"Living World enforce: {line}")
            return kept
        except Exception:
            self.errors += 1
            logger.exception("Living World: enforcement gate failed; passing the tool calls unchanged")
            return actions

    def _enforce_notes(self, text: str, context: Any) -> list[str]:
        """The player orders a follower here to attack or arrest someone here: the follower's decision, worked out by
        the rules and stored before the AI speaks, so the reply and any Attack call agree."""
        if (not self.enforce or self.store is None or self.conv_id is None or context is not self._context
                or not text or not text.strip() or debug_lines.is_debug(text)):
            return []
        if self._enforce_seen == (self.conv_id, text):
            return []
        self._enforce_seen = (self.conv_id, text)
        try:
            from livingworld.enforce import conscience as enforce_conscience, prompts as enforce_prompts
            from livingworld.law import code as law_code
            action = enforce_prompts.order_in(text)
            if action is None:
                return []
            people = self._enforce_people(context.npcs_in_conversation)
            player = next((p for p in people if p.is_player), None)
            low = text.lower()
            followers = [p for p in people if p.is_follower and not p.is_player]
            named = [p for p in followers if p.name.split()[0].lower() in low]
            followers = named or followers
            targets = [p for p in people if not p.is_player and not p.is_follower and p.name.split()[0].lower() in low]
            if not followers or len(targets) != 1 or player is None:
                return []
            target, now = targets[0], context.game_days
            hold = law_code.hold_of(getattr(context, "location", None))
            notes = []
            with self.store.transaction() as db:
                for f in followers[:2]:
                    d = enforce_conscience.judge(db, f.npc_id, target.npc_id, player.npc_id, now, action=action,
                                                 in_service=True, hold=hold)
                    enforce_conscience.store(db, f.npc_id, target.npc_id, d, now, action=action,
                                             ordered_by_id=player.npc_id, source="words", conv_id=self.conv_id)
                    row = enforce_conscience.latest(db, f.npc_id, target.npc_id)
                    notes.append(enforce_prompts.decision_note(f.name, target.name, player.name, row))
            for n in notes:
                logger.log(23, f"Living World enforce: {n}")
            return notes
        except Exception:
            self.errors += 1
            logger.exception("Living World: enforcement order note failed; carrying on")
            return []

    def _enforce_lines(self, npc_id: int, now: float) -> list[str]:
        if not self.enforce or self.store is None:
            return []
        try:
            from livingworld.enforce import prompts as enforce_prompts
            with self.store.reading() as db:
                return enforce_prompts.recall_lines(db, npc_id, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: enforcement recall lines failed; carrying on")
            return []

    def _legal_lines(self, npc_id: int, character: Any, now: float) -> list[str]:
        """What this NPC knows of the law here, by who they are (livingworld/law/literacy.py): nothing unless the
        player's last words touch the law, then at most two lines."""
        if not self.law or self.store is None or not self._player_said:
            return []
        try:
            from livingworld.law import code as law_code
            hold = law_code.hold_of(getattr(self._context, "location", None))
            if hold is None:
                return []
            facts = self._guard_facts.get(character.ref_id)
            with self.store.reading() as db:
                return law_literacy.lines(db, npc_id, character.name, hold, self._player_said, now,
                                          is_guard=bool(facts and facts.is_guard))
        except Exception:
            self.errors += 1
            logger.exception("Living World: law prompt lines failed; carrying on")
            return []

    def _lordship_lines(self, npc_id: int, name: str, player_id: int | None, player_name: str, now: float) -> list[str]:
        """For a court official: the charter, last month's reckoning and their own view of the Wardens."""
        if not self.lordship or self.store is None:
            return []
        try:
            with self.store.reading() as db:
                return lordship_prompts.official_lines(db, npc_id, name, player_id, player_name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: lordship prompt lines failed; carrying on")
            return []

    # ---- The First Ten, the Whiterun Company (livingworld/company) ----
    def _company_records(self, raw: list[str]) -> None:
        """The game's ``company`` records (PlainsWardensCompany.esp): the commission, the muster, the bout."""
        from livingworld.company import ingest as company_ingest
        result = company_ingest.ingest(self.store, PerceptionPipeline(self.store).identities, raw)
        if result.applied or result.skipped:
            logger.log(23, f"Living World company: {result.applied} record(s) stored, {result.duplicate} repeated,"
                           f" {result.skipped} skipped")

    def _company_lines(self, npc_id: int, name: str, present: list[int], player_name: str, now: float) -> list[str]:
        if not self.company or self.store is None:
            return []
        try:
            from livingworld.company import prompts as company_prompts
            with self.store.reading() as db:
                return company_prompts.lines(db, npc_id, name, present, player_name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: company prompt lines failed; carrying on")
            return []

    def _company_words(self, text: str, context: Any) -> None:
        """The player's words that ask the company plugin to act (company/words.py); sent with the next NPC line."""
        if not self.company or self.store is None or self.conv_id is None or context is not self._context or not text:
            return
        if debug_lines.is_debug(text) or self._company_seen == (self.conv_id, text):
            return
        self._company_seen = (self.conv_id, text)
        try:
            from livingworld.company import prompts as company_prompts, store as company_store, words as company_words
            now = context.game_days
            ids = [self._npc_ids.get(c.ref_id) or self._register(c, now)
                   for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
            with self.store.reading() as db:
                keys = {company_prompts.person_key(db, i) for i in ids} - {None}
                soldiers = sum(1 for i in ids if company_store.profile(db, i) is not None)
            self._company_do += company_words.actions(text, keys, soldiers)
        except Exception:
            self.errors += 1
            logger.exception("Living World: company words failed; carrying on")

    # ---- Plains Wardens detachments (livingworld/wardens) ----
    def _refresh_wardens(self, now: float) -> None:
        """Once per conversation: each commander covers any post left with nobody fit for duty (wardens/command.py)."""
        if not self.wardens or self.store is None or self._wardens_refreshed == self.conv_id:
            return
        self._wardens_refreshed = self.conv_id
        try:
            from livingworld.wardens import command as wardens_command, store as wardens_store
            with self.store.transaction() as db:
                for det in wardens_store.detachments(db):
                    for v in wardens_command.rebalance(db, det, now):
                        logger.log(23, f"Living World Wardens: {det.name}: {v.reason}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: Wardens upkeep failed; carrying on")

    def _wardens_notes(self, text: str, context: Any) -> list[str]:
        """The player's orders to a detachment commander in this conversation, decided by the rules (wardens/command.py),
        as notes for the dialogue model so the commander answers with the decision and its reason."""
        if not self.wardens or self.store is None or self.conv_id is None or context is not self._context or not text:
            return []
        if debug_lines.is_debug(text) or self._wardens_seen == (self.conv_id, text):
            return []
        self._wardens_seen = (self.conv_id, text)
        from livingworld.wardens import orders as wardens_orders, words as wardens_words
        found = wardens_words.orders(text)
        if not found:
            return []
        try:
            now = context.game_days
            people = {self._npc_ids.get(c.ref_id) or self._register(c, now): c.name
                      for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character}
            with self.store.transaction() as db:
                notes = wardens_orders.apply(db, found, people, now)
            for n in notes:
                logger.log(23, f"Living World Wardens: {n}")
            return notes
        except Exception:
            self.errors += 1
            logger.exception("Living World: Wardens orders failed; carrying on")
            return []

    def _wardens_lines(self, npc_id: int, name: str, present: list[int], player_name: str) -> list[str]:
        """A Warden's two identities and post, a commander's detachment, or a secret this NPC holds about someone here."""
        if not self.wardens or self.store is None:
            return []
        try:
            hour = getattr(self._context, "ingame_time", None)
            if hour is None and self._context is not None:
                hour = (self._context.game_days % 1) * 24
            with self.store.reading() as db:
                return wardens_prompts.lines(db, npc_id, name, present, hour, player_name,
                                             self._context.game_days if self._context is not None else None)
        except Exception:
            self.errors += 1
            logger.exception("Living World: Wardens prompt lines failed; carrying on")
            return []

    # ---- the Whiterun Crisis (livingworld/crisis) ----
    def _refresh_crisis(self, now: float, present: list[int]) -> None:
        """Once per conversation: the embassy memory for anyone present at it met for the first time, then the days
        that have passed (crisis/director.py)."""
        if not self.crisis or self.store is None or self._crisis_refreshed == self.conv_id:
            return
        self._crisis_refreshed = self.conv_id
        try:
            from livingworld.crisis import director as crisis_director, seed as crisis_seed
            with self.store.transaction() as db:
                for npc_id in present:
                    if crisis_seed.attach_pending(db, npc_id, now):
                        logger.log(23, f"Living World crisis: gave npc {npc_id} their memory of the embassy")
                done = crisis_director.catch_up(db, now)
            for line in done:
                logger.log(23, f"Living World crisis: {line}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: crisis catch-up failed; carrying on")

    def _crisis_lines(self, npc_id: int, name: str, player_name: str, now: float) -> list[str]:
        if not self.crisis or self.store is None:
            return []
        try:
            from livingworld.crisis import prompts as crisis_prompts
            with self.store.reading() as db:
                return crisis_prompts.lines(db, npc_id, name, player_name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: crisis prompt lines failed; carrying on")
            return []

    # ---- autonomous information exchange (livingworld/intel) ----
    def _refresh_intel(self, now: float) -> None:
        """Once per conversation: every network works the 6-hour periods that have passed (intel/tick.py)."""
        if not self.intel or self.store is None or self._intel_refreshed == self.conv_id:
            return
        self._intel_refreshed = self.conv_id
        try:
            from livingworld.intel import tick as intel_tick
            with self.store.transaction() as db:
                done = intel_tick.catch_up(db, now)
            for key, periods in done.items():
                if periods:
                    logger.log(23, f"Living World intel: {key}: {len(periods)} period(s) worked; last {periods[-1]}")
        except Exception:
            self.errors += 1
            logger.exception("Living World: intel catch-up failed; carrying on")

    def _intel_lines(self, npc_id: int, present: list[int], player_id: int | None, now: float) -> list[str]:
        """A seat holder's place in their network, what they hold that everyone here may hear, their orders, and the
        report they owe the player (said once, the first time they speak to the player alone in this conversation)."""
        if not self.intel or self.store is None:
            return []
        try:
            from livingworld.intel import prompts as intel_prompts
            key = (self.conv_id, npc_id)
            first = key not in self._intel_reports
            with self.store.transaction() as db:
                lines = intel_prompts.lines(db, npc_id, present, now, deliver_reports=first and player_id in present)
            said = [l for l in lines if l.startswith("You came to give your report")]
            if said:
                self._intel_reports[key] = said
            elif lines and self._intel_reports.get(key):
                lines = lines[:-1] + [l.replace("You came to give your report. Give it now",
                                                "You are giving your report; carry on with it if not finished")
                                      for l in self._intel_reports[key]] + lines[-1:]
            return lines
        except Exception:
            self.errors += 1
            logger.exception("Living World: intel prompt lines failed; carrying on")
            return []

    def _intel_notes(self, text: str, context: Any) -> list[str]:
        """The player approving or declining an order that waits for them, or asking for the latest intelligence."""
        if not self.intel or self.store is None or self.conv_id is None or context is not self._context or not text:
            return []
        if debug_lines.is_debug(text) or self._intel_seen == (self.conv_id, text):
            return []
        self._intel_seen = (self.conv_id, text)
        try:
            from livingworld.intel import words as intel_words
            now = context.game_days
            notes: list[str] = []
            people = [self._npc_ids.get(c.ref_id) or self._register(c, now)
                      for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
            with self.store.transaction() as db:
                for npc_id in people:
                    notes += intel_words.notes(db, npc_id, text, now)
            for n in notes:
                logger.log(23, f"Living World intel: {n}")
            return notes
        except Exception:
            self.errors += 1
            logger.exception("Living World: intel words failed; carrying on")
            return []

    # ---- companion initiative (livingworld/initiative) ----
    def _initiative_service(self):
        if self._initiative is None:
            from livingworld.initiative.service import InitiativeService
            from livingworld.initiative.traits import USER_FILE, TraitBook
            folder = os.path.join(self.save_folder, "data", "livingworld")
            self._initiative = InitiativeService(TraitBook([os.path.join(folder, USER_FILE)]))
            self._initiative.mood_of = self._initiative_mood
        return self._initiative

    @staticmethod
    def _initiative_mood(db, npc_id: int, now: float) -> float:
        """How the companion's carried mood moves their remarks on the player's conduct (-0.2..0.2): upset more."""
        mood = moods.carried_over(db, npc_id, now)
        if mood is None:
            return 0.0
        return max(-0.2, min(0.2, (moods.NEUTRAL - mood.score) / 20.0))

    def initiative_request(self, request: dict[str, Any], talking: bool = False) -> dict[str, Any]:
        """The game's initiative poll, outside any conversation. Never answers with an error reply."""
        from livingworld import initiative as K
        from livingworld.initiative.service import empty_reply
        reply: dict[str, Any] = empty_reply()
        reply[comm_consts.KEY_REPLYTYPE] = K.REPLY
        if not self.initiative:
            reply[K.KEY_POLL_AFTER] = 120.0
            return reply
        try:
            world_id = self.world_for_name(str(request.get(K.KEY_WORLD_ID) or ""))
            store = self._store_for(world_id) if world_id else self.store
            if store is None:
                return reply
            started = time.perf_counter()
            reply.update(self._initiative_service().handle(store, request, talking or self._context is not None
                                                           and self.conv_id is not None))
            took = (time.perf_counter() - started) * 1000.0
            if took > 60:
                logger.log(23, f"Living World initiative: poll took {took:.0f} ms")
        except Exception:
            self.errors += 1
            logger.exception("Living World: initiative poll failed; carrying on")
        reply[comm_consts.KEY_REPLYTYPE] = K.REPLY
        return reply

    def _initiative_started(self, context: Any) -> None:
        self._init_talk = None
        self._init_opened = False
        self._init_waits = 0
        if not self.initiative or self._initiative is None:
            return
        try:
            talk = self._initiative.claim(context.npcs_in_conversation.get_all_characters())
            if talk is None:
                return
            talk.conv_id = self.conv_id
            self._init_talk = talk
            from livingworld.initiative import history as IH
            with self.store.transaction() as db:
                IH.change(db, talk.remark_id, "started", context.game_days, conv_id=self.conv_id)
            logger.log(23, f"Living World initiative: {talk.name} opens conversation {self.conv_id} ({talk.category})")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not attach the companion's remark; carrying on")

    def _initiative_brief(self, npc_id: int, character: Any) -> str:
        talk = self._init_talk
        if talk is None or talk.conv_id != self.conv_id:
            return ""
        if talk.npc_id is not None and talk.npc_id != npc_id:
            return ""
        if talk.npc_id is None and str(character.ref_id).lower().lstrip("0") != talk.mantella_id.lstrip("0"):
            return ""
        return talk.brief

    @_never_raises
    def initiative_opener(self, context: Any) -> str | None:
        """The stand-in line that lets the companion speak first (nobody said it; never credited to the player)."""
        talk = self._init_talk
        if talk is None or self._init_opened or context is not self._context:
            return None
        player = context.npcs_in_conversation.get_player_character()
        if player is None:
            return None
        self._init_opened = True
        from livingworld.initiative import compose
        return compose.stand_in(talk.name, player.name)

    @_never_raises
    def initiative_silence(self, context: Any) -> float:
        """Seconds to wait for the player before a remark is let go unanswered (0 = wait as usual)."""
        talk = self._init_talk
        if talk is None or context is not self._context or not talk.spoken or talk.answered is not None \
                or self._init_waits > 0:
            return 0.0
        self._init_waits += 1
        from livingworld import initiative as K
        return K.question_wait() if talk.kind == "question" else K.silence_wait()

    @_never_raises
    def initiative_unanswered(self, context: Any) -> None:
        talk = self._init_talk
        if talk is None or talk.answered is not None:
            return
        talk.answered = False
        from livingworld.initiative import history as IH
        with self.store.transaction() as db:
            IH.change(db, talk.remark_id, "unanswered", context.game_days, conv_id=self.conv_id)
        logger.log(23, f"Living World initiative: {talk.name}'s {talk.kind} went unanswered; ending quietly")

    def _initiative_line(self, npc_id: int, text: str) -> None:
        talk = self._init_talk
        if talk is None or talk.spoken or (talk.npc_id is not None and talk.npc_id != npc_id):
            return
        talk.spoken = True
        if talk.npc_id is None:
            talk.npc_id = npc_id
        try:
            from livingworld.initiative import history as IH
            with self.store.transaction() as db:
                IH.change(db, talk.remark_id, "spoken", self._context.game_days, text=text, conv_id=self.conv_id)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not note the companion's remark; carrying on")

    def _initiative_answered(self) -> None:
        talk = self._init_talk
        if talk is None or not talk.spoken or talk.answered is not None:
            return
        talk.answered = True
        try:
            from livingworld.initiative import history as IH
            with self.store.transaction() as db:
                IH.change(db, talk.remark_id, "answered", self._context.game_days, conv_id=self.conv_id)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not note the answer to a remark; carrying on")

    def _initiative_closed(self, game_days: float | None) -> None:
        talk, self._init_talk = self._init_talk, None
        if self._initiative is not None:
            self._initiative.finish()
        if talk is None or talk.answered is not None or not talk.spoken or self.store is None:
            return
        try:
            from livingworld.initiative import history as IH
            with self.store.transaction() as db:
                IH.change(db, talk.remark_id, "unanswered", float(game_days or 0.0), conv_id=self.conv_id)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not close the companion's remark; carrying on")

    # ---- the courier network (livingworld/courier) ----
    def _refresh_courier(self, now: float, present: list[int]) -> None:
        """Once per person per conversation: the network's periods are caught up, a meeting someone summoned the player
        to is settled, and the sender's prompt lines (why they wrote, how their letters went) are kept."""
        if not self.courier or self.store is None:
            return
        todo = [n for n in present if (self.conv_id, n) not in self._courier_seen]
        if not todo:
            return
        self._courier_seen.update((self.conv_id, n) for n in todo)
        try:
            from livingworld.courier import service as courier_service
            started = time.perf_counter()
            with self.store.transaction() as db:
                lines = courier_service.conversation_start(db, todo, now)
            for npc_id, ls in lines.items():
                self._courier_lines[(self.conv_id, npc_id)] = ls
            took = (time.perf_counter() - started) * 1000.0
            if lines or took > 50:
                logger.log(23, f"Living World courier: conversation start for {len(todo)} person(s) in {took:.0f} ms,"
                               f" {len(lines)} with letters")
        except Exception:
            self.errors += 1
            logger.exception("Living World: courier catch-up failed; carrying on")

    def courier_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """The courier plugin's own request, outside any conversation (poll, dispatched, received, read, answer).
        Never answers with an error reply."""
        from livingworld import courier as K
        from livingworld.courier import service as courier_service
        reply: dict[str, Any] = courier_service.empty_reply()
        reply[comm_consts.KEY_REPLYTYPE] = K.REPLY
        reply[K.KEY_OP] = str(request.get(K.KEY_OP) or "")
        if not self.courier:
            return reply
        try:
            world_id = self.world_for_name(str(request.get(K.KEY_WORLD_ID) or ""))
            store = self._store_for(world_id) if world_id else self.store
            if store is None:
                return reply
            now = request.get(K.KEY_GAME_DAYS)
            if now is None:
                now = store.scalar("SELECT MAX(game_time) FROM utterance") or 0.0
            started = time.perf_counter()
            with store.transaction() as db:
                reply.update(courier_service.handle(db, request, float(now)))
            took = (time.perf_counter() - started) * 1000.0
            if took > 50:
                logger.log(23, f"Living World courier: {reply[K.KEY_OP]} took {took:.0f} ms")
        except Exception:
            self.errors += 1
            logger.exception("Living World: courier request failed; carrying on")
        reply[comm_consts.KEY_REPLYTYPE] = K.REPLY
        return reply

    # ---- the Steward's Desk (livingworld/governance) ----
    def _refresh_governance(self, now: float) -> None:
        """Once per conversation: every court day that has ended is worked (governance/tick.py)."""
        if not self.governance or self.store is None or self._gov_refreshed == self.conv_id:
            return
        self._gov_refreshed = self.conv_id
        try:
            from livingworld.governance import tick as gov_tick
            with self.store.transaction() as db:
                r = gov_tick.catch_up(db, now)
            if r.days or r.skipped:
                logger.log(23, f"Living World governance: {len(r.days)} court day(s) worked in {r.took_ms:.0f} ms"
                               f" ({r.petitions} petition(s), {r.decisions} decision(s), {r.consequences} consequence(s))"
                               + (f"; skipped {r.skipped} older day(s)" if r.skipped else "")
                               + (f"; {'; '.join(r.reviews)}" if r.reviews else ""))
        except Exception:
            self.errors += 1
            logger.exception("Living World: governance catch-up failed; carrying on")

    def _governance_lines(self, npc_id: int, name: str, player_id: int | None, player_name: str, now: float) -> list[str]:
        """A court official's (or petitioner's) view of the court's business; a weekly report owed is given once."""
        if not self.governance or self.store is None:
            return []
        try:
            from livingworld.governance import prompts as gov_prompts
            key = (self.conv_id, npc_id)
            first = key not in self._gov_lines_said
            self._gov_lines_said.add(key)
            started = time.perf_counter()
            with self.store.transaction() as db:
                lines = gov_prompts.lines(db, npc_id, name, player_id, player_name, now, deliver_reports=first)
            took = (time.perf_counter() - started) * 1000.0
            if took > 20:
                logger.log(23, f"Living World governance: prompt lines for {name} took {took:.0f} ms")
            return lines
        except Exception:
            self.errors += 1
            logger.exception("Living World: governance prompt lines failed; carrying on")
            return []

    def _governance_notes(self, text: str, context: Any) -> list[str]:
        """The player's words at the steward's desk: petitions, the treasury, decisions after a spoken yes."""
        if (self._gov_desk is None or self.store is None or self.conv_id is None or context is not self._context
                or not text or not text.strip()):
            return []
        if debug_lines.is_debug(text) or self._gov_seen == (self.conv_id, text):
            return []
        self._gov_seen = (self.conv_id, text)
        try:
            from livingworld.governance import core as gov_core
            now = context.game_days
            people = [self._npc_ids.get(c.ref_id) or self._register(c, now)
                      for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
            with self.store.transaction() as db:
                present = {}
                for n in people:
                    role = gov_core.role_of(db, n)
                    if role:
                        present[n] = role
                notes = self._gov_desk.player_said(db, text.strip(), present, now, self.conv_id)
            if self._gov_desk.appointed:
                self._gov_desk.appointed = False
                self._gov_give_ledger = True
            for n in notes:
                logger.log(23, f"Living World governance: {n}")
            return notes
        except Exception:
            self.errors += 1
            logger.exception("Living World: governance words failed; carrying on")
            return []

    def _governance_hints(self) -> list[str]:
        """The desk's question for the player and, at most two at a time, news from court not yet shown."""
        out = self._gov_desk.take_notices() if self._gov_desk is not None else []
        if not self.governance or self.store is None or self._context is None:
            return out
        try:
            from livingworld.governance import core as gov_core
            with self.store.transaction() as db:
                out += gov_core.take_notices(db, self._context.game_days, limit=2)
        except Exception:
            self.errors += 1
            logger.exception("Living World: governance notices failed; carrying on")
        return out

    def _governance_start_keys(self) -> dict[str, Any]:
        """At conversation start: the player's post at court and the petitions waiting for them (LWStewardLedger)."""
        if not self.governance or self.store is None:
            return {}
        try:
            from livingworld import governance as G
            from livingworld.governance import core as gov_core, ledger_book, post as gov_post
            with self.store.reading() as db:
                player = gov_core.player_id(db)
                status = gov_post.post(db, player).status if player is not None else "none"
                waiting = ledger_book.waiting_for_player(db) if status == "active" else 0
            return {G.KEY_POST: status, G.KEY_POST_WAITING: int(waiting)}
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not send the court post; carrying on")
            return {}

    def governance_ledger(self, request: dict[str, Any]) -> dict[str, Any]:
        """The game opened the Court Ledger (or the "Court business" power): the pages to show. Outside any conversation;
        the court's days are caught up first. Never answers with an error reply."""
        from livingworld import governance as G
        reply: dict[str, Any] = {comm_consts.KEY_REPLYTYPE: G.REPLY_LEDGER, G.KEY_PAGES: [], G.KEY_TITLE: "Court Ledger",
                                 G.KEY_WAITING: 0}
        if not self.governance:
            reply[G.KEY_PAGES] = ["The ledger's pages are blank."]
            return reply
        try:
            from livingworld.governance import ledger_book, tick as gov_tick
            world_id = self.world_for_name(str(request.get(G.KEY_WORLD_ID) or ""))
            store = self._store_for(world_id) if world_id else self.store
            if store is None:
                reply[G.KEY_PAGES] = ["The ink has run; the ledger cannot be read."]
                return reply
            now = request.get(G.KEY_GAME_DAYS)
            if now is None:
                now = store.scalar("SELECT MAX(game_time) FROM utterance") or 0.0
            now = float(now)
            section = str(request.get(G.KEY_SECTION) or "all").lower()
            if section not in ledger_book.SECTIONS:
                section = "all"
            started = time.perf_counter()
            with store.transaction() as db:
                r = gov_tick.catch_up(db, now)
                reply[G.KEY_PAGES] = ledger_book.pages(db, now, section) or ["Nothing has been entered yet."]
                reply[G.KEY_WAITING] = ledger_book.waiting_for_player(db)
            logger.log(23, f"Living World governance: ledger read ({section}), {len(r.days)} day(s) worked, "
                           f"{(time.perf_counter() - started) * 1000.0:.0f} ms")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not open the Court Ledger; carrying on")
            if not reply[G.KEY_PAGES]:
                reply[G.KEY_PAGES] = ["The ink has run; the ledger cannot be read."]
        return reply

    def _companion_lines(self, character: Any, npc_id: int, squad_lines: list[str], player_id: int | None,
                         player_name: str) -> list[str]:
        """Following the player is a settled state, not news (memory/routine.py), and what they agreed to do with the
        player (social/commitments.py)."""
        out: list[str] = []
        try:
            from livingworld.memory import routine
            if routine.enabled() and not squad_lines and self._followers.get(character.ref_id):
                out.append(f"{character.name} is travelling with {player_name} as a companion. That is settled: "
                           f"{character.name} does not ask again whether to come along, and takes plain orders to "
                           f"follow, wait or mount up as ordinary.")
            from livingworld.social import commitments
            if commitments.enabled() and player_id is not None and self.store is not None:
                with self.store.reading() as db:
                    out += commitments.prompt_lines(db, npc_id, character.name, player_id, player_name)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not write the companion lines; leaving them out")
        return out

    def _squad_lines(self, npc_id: int, name: str) -> list[str]:
        """For a member of the player's party (or someone just asked): who they walk with and how."""
        if not self.squad or self.store is None:
            return []
        try:
            with self.store.reading() as db:
                squad = squad_service.squad_of(db, npc_id)
                if squad is None:
                    return []
                status = next(m.status for m in squad_service.members(db, squad.squad_id) if m.npc_id == npc_id)
                mates = [self._squad_label(db, m.npc_id) for m in squad_service.members(db, squad.squad_id)
                         if m.npc_id != npc_id and m.status == "active"]
                return squad_words.member_lines(self._squad_label(db, npc_id), self._squad_label(db, squad.leader_id),
                                                squad.formation, mates, status)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not write the party lines; leaving them out")
            return []

    def _fellow_guard_lines(self, npc_id: int, name: str, present_ids: list[int]) -> list[str]:
        """For a guard with a personal name: who else in this conversation has one, so they are not mistaken for them."""
        if not self.guard_names or self.store is None:
            return []
        try:
            with self.store.reading() as db:
                mine = identity_guard.guard_name(db, npc_id)
                others = [n for i in present_ids if i != npc_id
                          for n in [identity_guard.guard_name(db, i)] if n]
            return [guard_prompts.fellow_guards(name, mine, others)] if mine and others else []
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not list the other named guards here; leaving it out")
            return []

    def _guard_lines(self, npc_id: int, name: str) -> list[str]:
        if not self.guard:
            return []
        try:
            scene = self._guard_scene()
            return self._guard_for(self.store).lines_for(npc_id, name, scene) if scene else []
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add guard lines; leaving them out")
            return []

    def _guard_actions(self, sentence: Any) -> dict[str, Any]:
        """Handle EnlistRecruit / ReportDuty / PayWages on this line (once) and return the reply keys it needs."""
        if not self.guard or self._context is None or id(sentence) in self._guard_sent:
            return {}
        wanted = [a for a in self._line_actions(sentence) if a.get("identifier") in GUARD_ACTIONS]
        if not wanted:
            return {}
        self._guard_sent.add(id(sentence))
        self._release_held(sentence, GUARD_ACTIONS)
        scene = self._guard_scene()
        speaker = sentence.speaker
        if scene is None or speaker is None or speaker.is_player_character:
            return {}
        keys: dict[str, Any] = {}
        guard = self._guard_for(self.store)
        for action in wanted:
            # the leader: the NPC named in the call (advanced actions), else the speaker, else the one leader present
            source = (action.get("arguments") or {}).get("source")
            name = source[0] if isinstance(source, list) and source else source
            who = next((c for c in self._context.npcs_in_conversation.get_all_characters()
                        if name and not c.is_player_character and c.name.lower() == str(name).lower()), speaker)
            npc_id = self._npc_ids.get(who.ref_id) or self._register(who, scene.now)
            npc_id = (guard.leader_for(npc_id, scene) if action["identifier"] == GUARD_ENLIST
                      else guard.superior_for(npc_id, scene))
            result, issue = guard.action(action["identifier"], npc_id, scene)
            logger.log(23, f"Living World guard: {who.name} {action['identifier']}: {result}")
            if issue is not None and issue.key_value():
                keys[KEY_GUARD_ISSUE] = issue.key_value()
                keys[KEY_GUARD_ISSUE_IDS] = issue.form_ids()
                keys[KEY_GUARD_ISSUE_PLUGINS] = issue.plugins()
                keys[KEY_GUARD_ISSUE_COUNTS] = issue.item_counts()
        return keys

    # ---- actions that came without a line (tool calls) ----
    # A tool call (from Mantella's separate tool-calling model, or the main model's tool call) reaches the
    # game as an action-only reply before the NPC speaks. The guard's armour, wages and fines ride on a
    # spoken line (the game hands them over with it), so those actions are held for the speaker's next line.
    HELD_ACTIONS = (*GUARD_ACTIONS, decency.FINE_ACTION)

    @_never_raises
    def action_only(self, sentence: Any) -> None:
        """An action-only reply went to the game: keep the actions that need a spoken line for the next one."""
        speaker = getattr(sentence, "speaker", None)
        if self._context is None or speaker is None or speaker.is_player_character:
            return
        held = [a for a in (getattr(sentence, "actions", None) or [])
                if isinstance(a, dict) and a.get("identifier") in self.HELD_ACTIONS]
        if held:
            self._held_actions.setdefault(speaker.ref_id, []).extend(held)
            logger.log(23, f"Living World: holding {[a['identifier'] for a in held]} for {speaker.name}'s next line")

    def _line_actions(self, sentence: Any) -> list[dict[str, Any]]:
        """The actions on this line, plus any held for its speaker from an action-only reply."""
        own = [a for a in (getattr(sentence, "actions", None) or []) if isinstance(a, dict)]
        speaker = getattr(sentence, "speaker", None)
        held = self._held_actions.get(speaker.ref_id, []) if speaker is not None else []
        seen = {a.get("identifier") for a in own}
        return own + [a for a in held if a.get("identifier") not in seen]

    def _release_held(self, sentence: Any, identifiers: Any) -> None:
        speaker = getattr(sentence, "speaker", None)
        if speaker is None or speaker.ref_id not in self._held_actions:
            return
        rest = [a for a in self._held_actions[speaker.ref_id] if a.get("identifier") not in identifiers]
        if rest:
            self._held_actions[speaker.ref_id] = rest
        else:
            del self._held_actions[speaker.ref_id]

    @_never_raises
    def filter_tool_actions(self, actions: list, messages: Any, characters: Any) -> list:
        """Tool calls before they go to the game: consequential ones held while the player's order needs
        clarifying (speech safeguard), and AddToConversation only for people the player asked for."""
        if self._speech is not None and actions:
            before = len(actions)
            actions = self._speech.hold(actions)
            if len(actions) < before:
                logger.log(23, f"Living World speech: held {before - len(actions)} action(s) until the player's order is clear")
        if self.enforce and actions:
            actions = self._enforce_gate(actions, messages, characters)
        if not self.asked_joins or not actions or not characters.contains_player_character():
            return actions
        from livingworld.dialogue.group import last_user_text
        said = last_user_text(messages)
        kept, dropped = joins.keep_asked(actions, said)
        if dropped:
            logger.log(23, f"Living World: not adding {', '.join(dropped)} to the conversation (the player did not ask)")
        return kept

    def _thane_hold(self, db, guard_id: int, player_id: int) -> str | None:
        """The hold ``guard_id`` serves, when the player is its thane (the game's own word, or a debug grant)."""
        from livingworld.guard import orgs as GO, profiles as GP, store as GS
        p = GP.get(db, guard_id)
        org = GO.by_key(p.org_key) if p is not None else None
        if org is None:
            return None
        if org.hold in self._thane_of or GS.last_event_gt(db, "thane", player_id, org.key) is not None:
            return org.hold
        return None

    def _decency_fine(self, sentence: Any) -> dict[str, Any]:
        """PayFine on a guard's line (once): the gold the game takes from the player for public nakedness."""
        if not self.decency or self._context is None or self.store is None or id(sentence) in self._fine_sent:
            return {}
        if not any(a.get("identifier") == decency.FINE_ACTION for a in self._line_actions(sentence)):
            return {}
        self._fine_sent.add(id(sentence))
        self._release_held(sentence, (decency.FINE_ACTION,))
        speaker = sentence.speaker
        player = self._context.npcs_in_conversation.get_player_character()
        if speaker is None or speaker.is_player_character or player is None:
            return {}
        now = self._context.game_days
        guard_id = self._npc_ids.get(speaker.ref_id) or self._register(speaker, now)
        player_id = self._npc_ids.get(player.ref_id) or self._register(player, now)
        with self.store.transaction() as db:
            gold = decency.pay(db, guard_id, player_id, now, getattr(self._context, "location", None),
                               thane=self._thane_hold(db, guard_id, player_id) is not None)
        logger.log(23, f"Living World decency: {speaker.name} PayFine -> {gold} gold")
        return {decency.KEY_FINE_GOLD: gold, decency.KEY_FINE_GUARD: speaker.name} if gold else {}

    def _touch_keys(self, sentence: Any) -> dict[str, Any]:
        """AllowTouch / StopTouch on an NPC line: what the game should let pass (livingworld/touch)."""
        if self._touch is None or self._context is None or self.store is None:
            return {}
        actions = [a for a in self._line_actions(sentence) if a.get("identifier") in (touch.ALLOW, touch.WITHDRAW)]
        if not actions:
            return {}
        self._release_held(sentence, (touch.ALLOW, touch.WITHDRAW))
        speaker = sentence.speaker
        if speaker is None or speaker.is_player_character:
            return {}
        now = self._context.game_days
        player = self._context.npcs_in_conversation.get_player_character()
        npc_id = self._npc_ids.get(speaker.ref_id) or self._register(speaker, now)
        player_id = (self._npc_ids.get(player.ref_id) or self._register(player, now)) if player else None
        with self.store.transaction() as db:
            return self._touch.handle(db, id(sentence), actions, npc_id, speaker.name, player_id,
                                      self._player_said, now)

    def _touch_breaches(self, raw: list[str]) -> None:
        """A hand where an NPC had not agreed (consent=breach on a grab): the game ended the agreement; so do we."""
        if self._touch is None or not self._touch.grants:
            return
        identities = IdentityRegistry(self.store)
        for rec in raw:
            if "consent=breach" not in rec.lower():
                continue
            try:
                record = parse_record(rec)
            except (BadRecord, ValueError):
                continue
            if record.type == "grab" and record.target is not None:
                self._touch.breach(identities.ensure_npc(record.target.identity(), record.game_time))

    def _carried_mood(self, npc_id: int, now: float) -> "moods.Mood | None":
        try:
            with self.store.transaction() as db:
                return moods.carried_over(db, npc_id, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not read an NPC's last mood; leaving it out")
            return None

    # ---- mood meter (called from ChatManager and GameStateManager) ----
    @_never_raises
    def mood_filter(self, character: Any, characters: Any) -> "moods.MoodFilter | None":
        """A filter that cuts mood tags out of ``character``'s streamed reply, or None when the meter is off."""
        if character.is_player_character or not self.handles_turn(characters):
            return None
        if not characters.contains_player_character():   # a social scene turn: scene tags, not mood tags
            return self._scenes.tag_filter(character)
        if not self.mood_meter:
            return None
        return moods.MoodFilter(lambda mood: self._mood_seen(character, mood))

    @_never_raises
    def mood_messages(self, messages: Any, character: Any) -> Any:
        """The messages for this NPC's AI call, with a reminder to open with a mood tag (never stored)."""
        context = self._context
        if context is not None and not context.npcs_in_conversation.contains_player_character():
            return messages   # a social scene turn: its note already explains the scene tag
        try:
            return moods.with_reminder(messages, character.name)
        except Exception:
            logger.exception("Living World: could not add the mood reminder; sending the messages as they are")
            return messages

    def _mood_seen(self, character: Any, mood: "moods.Mood") -> None:
        now = self._context.game_days
        npc_id = self._npc_ids.get(character.ref_id) or self._register(character, now)
        if self.body_language:   # the model's mood tag is advice: rules cap how far and which way it moves
            previous = self._carried_mood(npc_id, now)
            score = self._body_for(self.store).clamp_mood(npc_id, mood.score, previous.score if previous else None, now)
            if score != mood.score:
                logger.log(23, f"Living World mood: {character.name} said {mood.label} {mood.score}, kept at {score}")
                label = mood.label if abs(score - mood.score) <= 1 else moods.describe(score)
                mood = moods.Mood(label, score)
        with self.store.transaction() as db:
            moods.save(db, npc_id, mood, now)
            stage = drink_state(db, npc_id, now).stage
        if self.tasks:
            scene = self._player_scene()
            if scene is not None:
                self._work_for(self.store).mood(npc_id, mood.score, scene)
        text = moods.meter_text(character.name, mood, stage)
        logger.log(23, f"Living World mood: {text}")
        if self._moods_shown.get(npc_id) != text:
            self._moods_shown[npc_id] = text
            self._moods_to_send[character.ref_id] = text

    @_never_raises
    def line_reply_keys(self, sentence: Any) -> dict[str, Any]:
        """Extra keys for an NPC line sent to the game: the speaker's mood meter, when it changed."""
        speaker = getattr(sentence, "speaker", None)
        if speaker is None or sentence.is_narration:
            return {}
        keys = {}
        try:
            keys.update(self._decency_fine(sentence))
        except Exception:
            self.errors += 1
            logger.exception("Living World: a decency fine failed; carrying on without it")
        try:
            keys.update(self._guard_actions(sentence))
        except Exception:
            self.errors += 1
            logger.exception("Living World: a guard action failed; carrying on without it")
        try:
            keys.update(self._touch_keys(sentence))
        except Exception:
            self.errors += 1
            logger.exception("Living World: a touch agreement failed; carrying on without it")
        text = self._moods_to_send.pop(speaker.ref_id, None)
        if text:
            keys[KEY_MOOD] = text
        if self._face_to_send:
            keys[face_test.KEY_FACE], self._face_to_send = self._face_to_send, None
        if self._cavalry is not None:
            keys.update(self._cavalry.take_keys())   # spoken cavalry orders, carried out with this line
        try:
            keys.update(self._party_join_keys(sentence))
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not call a companion over to speak for the player; carrying on")
        false_claim = False
        try:
            false_claim = self._identity_check(sentence)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check an NPC line for a false name claim; carrying on")
        if self._fog_active() and self.store is not None and self.conv_id is not None:
            try:
                keys.update(self._fog_line_keys(sentence, learn_names=not false_claim))
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not check an NPC line for names and places; carrying on")
        keys.update(self._guard_name_keys())
        profiles = self._body_profiles()
        if profiles:
            keys[KEY_BODY] = profiles
        if self.guard and self.store is not None:     # each NPC line: joining or leaving can happen mid-conversation
            try:
                scene = self._guard_scene()
                change = self._guard_for(self.store).bed_change(scene) if scene else None
                if change is not None:
                    bed, own = change
                    keys[KEY_GUARD_BED_ID] = int(bed.form_id, 16)
                    keys[KEY_GUARD_BED_PLUGIN] = bed.plugin
                    keys[KEY_GUARD_BED_OWN] = own
                    logger.log(23, f"Living World guard: barracks bunk {bed.form_id} {'given' if own else 'taken back'}")
                chest = self._guard_for(self.store).chest_due(scene) if scene else None
                if chest is not None:
                    keys[KEY_GUARD_CHEST_ID] = int(chest.form_id, 16)
                    keys[KEY_GUARD_CHEST_PLUGIN] = chest.plugin
                    logger.log(23, f"Living World guard: footlocker {chest.form_id} to be placed by the bunk")
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not check the barracks bunk; carrying on")
        if self.guard and self.store is not None:
            try:
                keys.update(self._arrest_keys())
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not send a guard arrest to the game; carrying on")
        if self.guard and self.store is not None:
            try:
                keys.update(self._watch_keys())
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not send the guard watch windows; carrying on")
        if self.guard and self.store is not None:
            try:
                keys.update(self._duty_hud_keys())
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not send the guard duty objective; carrying on")
        if self.guard and self.store is not None:
            self._hints_to_send += self._guard_for(self.store).take_notices()   # shift started / over
        if self._trips is not None:
            self._hints_to_send += self._trips.take_notices()   # "Go with Alfhild to Battle-Born Farm? Say yes or no."
        if self._undress is not None:
            self._hints_to_send += self._undress.take_notices()   # "Fralia is taking off her tunic. Let Fralia? Say yes or no."
        if self._desk is not None:
            self._hints_to_send += self._desk.take_notices()   # "Salonia's marks: say one, two or three, or no:"
            orders = self._desk.take_orders()
            if orders:
                keys[side_jobs.KEY_JOB_DO] = orders
        if self._gov_desk is not None:
            self._hints_to_send += self._governance_hints()   # "Decide petition 3: ... ? Say yes or no." / news at court
        if self._company_do:
            from livingworld.company import KEY_DO
            keys[KEY_DO] = list(dict.fromkeys(self._company_do))
            logger.log(23, f"Living World company: asked the game to {', '.join(keys[KEY_DO])}")
            self._company_do = []
        if self._territory_do:
            keys[territory_debug.KEY_DO] = list(dict.fromkeys(self._territory_do))
            logger.log(23, f"Living World territory: asked the game to {', '.join(keys[territory_debug.KEY_DO])}")
            self._territory_do = []
        if self._gov_give_ledger:
            from livingworld.governance import KEY_GIVE_LEDGER
            keys[KEY_GIVE_LEDGER] = True
            self._gov_give_ledger = False
            logger.log(23, "Living World governance: the steward hands the player the Court Ledger")
        if self._hints_to_send:
            keys[KEY_HINTS] = self._hints_to_send
            self._hints_to_send = []
        return keys

    def _arrest_keys(self) -> dict[str, Any]:
        """G2f: an arrest the rules decided on (one per line) and prisoners to let out."""
        guard = self._guard_for(self.store)
        orders, releases = guard.take_arrest_orders()
        keys: dict[str, Any] = {}
        if orders:
            o = orders[0]
            guard.arrest_orders = orders[1:] + guard.arrest_orders   # any others go with the next line
            keys.update({KEY_GUARD_ARREST_NAME: o.name, KEY_GUARD_ARREST_MODE: o.mode, KEY_GUARD_ARREST_ID: o.arrest_id,
                         KEY_GUARD_ARREST_DAYS: o.days})
            if o.jail is not None and o.jail.form_id:
                keys[KEY_GUARD_JAIL_ID] = int(o.jail.form_id, 16)
                keys[KEY_GUARD_JAIL_PLUGIN] = o.jail.plugin
            logger.log(23, f"Living World guard: arrest {o.arrest_id} sent to the game: {o.name} {o.mode}")
        if releases:
            keys[KEY_GUARD_RELEASE] = releases
            logger.log(23, f"Living World guard: prisoners to let out: arrests {releases}")
        return keys

    def _watch_keys(self) -> dict[str, Any]:
        """G2e: the duty's watch windows, sent with the first NPC line of a conversation and whenever they change."""
        scene = self._guard_scene()
        plan = self._guard_for(self.store).watch_plan(scene) if scene else None
        if plan is None or plan.signature() == self._watch_sent:
            return {}
        self._watch_sent = plan.signature()
        from livingworld.guard import encounter as ENC, orgs as O
        cooldown = 3.0
        if plan.task_id:
            with self.store.transaction() as db:
                from livingworld.guard import store as GS
                svc = GS.current(db, scene.player_id)
                org = O.by_key(svc.org_key) if svc else None
                cooldown = ENC.config(org.key).npc_cooldown_days if org else cooldown
            logger.log(23, f"Living World guard: watch windows for duty {plan.task_id}: " + ", ".join(
                f"{w.win}@{w.at:.4f} {w.kind}" for w in plan.windows))
        return {KEY_GUARD_WATCH_TASK: plan.task_id, KEY_GUARD_WATCH_END: plan.end,
                KEY_GUARD_WATCH_AT: [w.at for w in plan.windows], KEY_GUARD_WATCH_WIN: [w.win for w in plan.windows],
                KEY_GUARD_WATCH_KIND: [1 if w.kind == ENC.APPROACH else 0 for w in plan.windows],
                KEY_GUARD_WATCH_OBS: [w.observation for w in plan.windows], KEY_GUARD_WATCH_COOLDOWN: cooldown}

    def _duty_hud_keys(self) -> dict[str, Any]:
        """The duty in hand as a journal objective the game keeps on show until the shift is over (guard/hud.py)."""
        scene = self._guard_scene()
        if scene is None or scene.player_id is None:
            return {}
        obj = duty_hud.objective_for(self.store, scene.player_id, scene.now) if duty_hud.enabled() else duty_hud.NONE
        if obj is None or obj.signature() == self._duty_hud_sent:
            return {}
        self._duty_hud_sent = obj.signature()
        if obj.task_id:
            logger.log(23, f"Living World guard: duty objective for task {obj.task_id}: '{obj.text}' end "
                           f"{obj.end:.4f} ready {obj.ready_at:.4f} report by {obj.report_by:.4f} seen={obj.seen}")
        return {KEY_DUTY_HUD_TASK: obj.task_id, KEY_DUTY_HUD_TEXT: obj.text, KEY_DUTY_HUD_END: obj.end,
                KEY_DUTY_HUD_READY: obj.ready_at, KEY_DUTY_HUD_REPORT_BY: obj.report_by, KEY_DUTY_HUD_SEEN: obj.seen,
                KEY_DUTY_HUD_BOSS: obj.boss, KEY_DUTY_HUD_BOSS_ID: obj.boss_ref, KEY_DUTY_HUD_BOSS_PLUGIN: obj.boss_plugin,
                KEY_DUTY_HUD_OUTCOME: obj.outcome, KEY_DUTY_HUD_LAST: obj.last_task,
                KEY_DUTY_HUD_EVERY: duty_hud.every_seconds(),
                KEY_DUTY_HUD_TARGET_ID: obj.target_ref, KEY_DUTY_HUD_TARGET_PLUGIN: obj.target_plugin}

    def start_reply_keys(self) -> dict[str, Any]:
        """Extra keys for the conversation start reply."""
        keys: dict[str, Any] = {KEY_QUIET_CHATTER: True} if self.quiet_chatter else {}
        if self.conv_id is not None:
            keys[conv_resume.KEY_CONV_ID] = int(self.conv_id)   # kept in the save, sent back after a load
        keys[conv_resume.KEY_RESUME_OFF] = not self.resume
        keys["mantella_lw_initiative_on"] = bool(self.initiative)   # companion initiative: the game polls only when on
        keys[KEY_BODY_ON] = bool(self.body_language)
        keys[KEY_GESTURES_ON] = bool(self.body_language and gestures_enabled())
        keys[KEY_GESTURE_NOTICES] = gesture_notices()
        keys[KEY_HANDSHAKE_ON] = bool(self.body_language and handshake_enabled())
        keys[KEY_SALUTE_ON] = bool(self.body_language and salute_enabled())
        keys[KEY_ADULT_GESTURES_ON] = bool(self.body_language and adult_gestures_enabled())
        keys[KEY_CONV_ANIM_ON] = bool(self.body_language and conv_anim_enabled())
        keys[KEY_PASSIVE_BODY_ON] = bool(self.body_language and passive_body_enabled())
        keys[intimate_scenes.KEY_INTIMACY_ON] = bool(self.intimacy)
        keys[confront.KEY_CONFRONT_ON] = bool(self.confront)
        keys[decency.KEY_DECENCY_ON] = bool(self.decency)
        keys.update(outfit_manager.start_keys(self.enabled))   # followers dressed again after a door or a load
        keys[surrender.KEY_SURRENDER_ON] = bool(self.surrender)
        keys[side_jobs.KEY_JOBS_ON] = bool(self.side_jobs)
        keys[KEY_PEEK_ON] = bool(self.peek and self.body_language)
        keys[touch.KEY_ON] = bool(self.touch)
        if self.confront and self.store is not None:
            try:
                with self.store.reading() as db:
                    keys[confront.KEY_COUPLES] = confront.couples(db)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not list the couples for the game; carrying on")
        if self.intimacy:
            from livingworld.intimacy import arousal
            keys[arousal.KEY_AROUSAL_KEY] = arousal.arousal_key()
        if self.body_language and self.store is not None:
            self._body_for(self.store).forget_sent()   # the first NPC line sends every participant's profile again
        wanting = self._wants_a_word()
        if wanting:
            keys[KEY_WANTS_A_WORD] = wanting
        if self.wardens and self.store is not None:
            try:
                from livingworld.wardens import sync as wardens_sync
                with self.store.reading() as db:
                    keys.update(wardens_sync.keys(db))   # who stands where (LWRiftenWatch.esp)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not send the Wardens' shifts; carrying on")
        keys[fog.KEY_FOG_ON] = bool(self.fog)
        if self.fog and self.store is not None:
            try:
                with self.store.reading() as db:
                    player = fog_names.player_id(db)
                    keys[fog.KEY_FOG_KNOWN] = fog_names.known_to_player(db, player) if player is not None else []
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not list the people the player knows; carrying on")
        self._fog_reveal = []
        self._fog_notes = []
        keys[guard_names.KEY_ON] = bool(self.guard_names)
        keys.update(self._guard_name_keys())
        keys.update(self._diary_keys())
        keys.update(self._governance_start_keys())
        if self.courier:
            from livingworld.courier import KEY_ON as COURIER_ON
            keys[COURIER_ON] = True
        return keys

    # ---- diaries (livingworld/diary) ----
    def _diary_keepers(self) -> list[tuple[Any, int]]:
        """(character, npc_id) for each participant who keeps a diary now."""
        if not self.diary or self.store is None or self._context is None:
            return []
        out = []
        with self.store.reading() as db:
            player = diaries.player_id(db)
            for c in self._context.npcs_in_conversation.get_all_characters():
                if c.is_player_character:
                    continue
                npc_id = self._npc_ids.get(c.ref_id)
                if npc_id is not None and diaries.is_keeper(db, npc_id, player):
                    out.append((c, npc_id))
        return out

    def _diary_keys(self) -> dict[str, Any]:
        keys: dict[str, Any] = {diary.KEY_DIARY_ON: bool(self.diary)}
        if not self.diary:
            return keys
        try:
            refs, ids, titles = [], [], []
            keepers = self._diary_keepers()
            with self.store.reading() as db:
                player = diaries.player_id(db)
                for character, npc_id in keepers:
                    raw = self._ref_raw.get(character.ref_id)
                    if raw is None:
                        continue
                    refs.append(raw)
                    ids.append(npc_id)
                    titles.append(diaries.title(db, npc_id, player, self._fog_active()))
            if refs:
                keys[diary.KEY_DIARY_REF_IDS] = refs
                keys[diary.KEY_DIARY_NPC_IDS] = ids
                keys[diary.KEY_DIARY_TITLES] = titles
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not list the diary keepers; carrying on")
        return keys

    def _queue_diaries(self, game_days: float) -> None:
        """After a conversation: each keeper in it writes (or rewrites) the day's entry, after the extraction
        job has stored this conversation's memories (jobs run in the order queued)."""
        with self.store.reading() as db:
            player = diaries.player_id(db)
            people = [r[0] for r in db.execute("SELECT npc_id FROM participant WHERE conv_id = ?", (self.conv_id,))]
            keepers = [n for n in people if diaries.is_keeper(db, n, player)]
        queue = JobQueue(self.store)
        for npc_id in keepers:
            queue.enqueue(diary.JOB, {"npc_id": npc_id, "player_id": player, "conv_id": self.conv_id,
                                      "day": int(game_days), "game_days": game_days,
                                      "bio": self._bios.get(npc_id)},
                          f"diary:conv:{self.conv_id}:{npc_id}")

    def diary_read(self, request: dict[str, Any]) -> dict[str, Any]:
        """The game opened a diary: the pages to show, and who (if anyone) caught the player reading it.
        Never answers with an error reply (the game would end a running conversation on one)."""
        reply: dict[str, Any] = {comm_consts.KEY_REPLYTYPE: diary.REPLY_READ, diary.KEY_PAGES: [],
                                 diary.KEY_TITLE: "Diary"}
        if not self.diary:
            reply[diary.KEY_PAGES] = ["The pages are blank."]
            return reply
        try:
            world_id = self.world_for_name(str(request.get(diary.KEY_WORLD_ID) or ""))
            store = self._store_for(world_id) if world_id else self.store
            if store is None:
                reply[diary.KEY_PAGES] = ["The handwriting is too cramped to make out."]
                return reply
            owner = int(request.get(diary.KEY_OWNER_NPC_ID) or 0)
            with store.reading() as db:
                player = diaries.player_id(db)
                known = db.execute("SELECT 1 FROM npc WHERE npc_id = ? AND is_player = 0", (owner,)).fetchone()
                if not known or player is None:
                    reply[diary.KEY_PAGES] = ["The handwriting is too cramped to make out."]
                    return reply
                reply[diary.KEY_TITLE] = diaries.title(db, owner, player, self._fog_active())
                reply[diary.KEY_PAGES] = diaries.pages(db, owner) or [
                    "Only a few lines so far, crossed out and written over. Nothing you can make out."]
            game_time = request.get(diary.KEY_GAME_DAYS)
            if game_time is None:
                game_time = store.scalar("SELECT MAX(game_time) FROM utterance") or 0.0
            diaries.record_read(store, owner, player, bool(request.get(diary.KEY_SEEN_BY_OWNER)),
                                list(request.get(diary.KEY_WITNESS_REF_IDS) or []),
                                list(request.get(diary.KEY_WITNESS_NAMES) or []),
                                request.get(diary.KEY_LOCATION) or None, float(game_time))
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not open the diary; carrying on")
            if not reply[diary.KEY_PAGES]:
                reply[diary.KEY_PAGES] = ["The handwriting is too cramped to make out."]
        return reply

    # ---- fog: names and places unknown until told (livingworld/fog) ----
    def _fog_active(self) -> bool:
        """Fog is on and the game build takes part (an older game build shows every name, so the NPCs are not
        told to pretend otherwise)."""
        return bool(self.fog and self._fog_game)

    @_never_raises
    def fog_summary(self, characters: list[Any], text: str) -> str:
        """Mantella's own summaries name the player; when none of the NPCs here was told that name, they read
        'the stranger' instead."""
        if not self._fog_active() or self.store is None or self._context is None or not text:
            return text
        player = self._context.npcs_in_conversation.get_player_character()
        if player is None:
            return text
        player_id = self._npc_ids.get(player.ref_id) or self._register(player, self._context.game_days)
        player_p = fog_names.Person(player_id, player.name)
        npcs = [self._npc_ids.get(c.ref_id) or self._register(c, self._context.game_days)
                for c in characters if not c.is_player_character]
        with self.store.reading() as db:
            if not npcs or any(fog_names.known_name(db, n, player_id) is not None for n in npcs):
                return text
            return fog_names.hide_player_name(db, npcs[0], player_p, text)

    def _fog_person(self, character: Any) -> "fog_names.Person":
        """Registers the character if need be, so call it outside a transaction."""
        npc_id = self._npc_ids.get(character.ref_id) or self._register(character, self._context.game_days)
        label = self.store.scalar("SELECT stranger_label FROM npc WHERE npc_id = ?", (npc_id,))
        return fog_names.Person(npc_id, character.name, label)

    def _fog_people(self, context: Any) -> tuple["fog_names.Person", list["fog_names.Person"]]:
        player = context.npcs_in_conversation.get_player_character()
        people = [self._fog_person(c) for c in context.npcs_in_conversation.get_all_characters()]
        player_p = next(p for p in people if player is not None and p.npc_id == self._npc_ids.get(player.ref_id))
        return player_p, people

    def _fog_note(self, learned: "fog_names.Learned") -> None:
        for line in learned.log:
            logger.log(23, f"Living World fog: {line}")
        self._fog_reveal += [n for n in learned.player_learned if n not in self._fog_reveal]
        self._fog_notes += [n for n in learned.notes if n not in self._fog_notes]

    @_never_raises
    def fog_notes(self, text: str, context: Any) -> list[str]:
        """Notes for the dialogue model with the player's line: names learned since the last one, the player's
        own introduction included. The system prompt is written once per conversation, so this is how a name
        learned mid-conversation reaches it."""
        identity, self._identity_notes = self._identity_notes, []
        if self.grounding and self.conv_id is not None and context is self._context and text and text.strip():
            self._place_player(text.strip(), context)
        places, self._place_notes = self._place_notes, []
        identity = identity + places
        if not self._fog_active() or self.conv_id is None or context is not self._context:
            return identity
        if text and text.strip():
            player_p, present = self._fog_people(context)
            with self.store.transaction() as db:
                self._fog_note(fog_names.player_line(db, player_p, text.strip(), present, context.game_days,
                                                     self.conv_id))
                if self.guard_names:
                    for line in guard_names.player_line(db, text.strip(), [p.npc_id for p in present],
                                                        player_p.npc_id, context.game_days, self.conv_id):
                        logger.log(23, f"Living World guard names: {line}")
        notes, self._fog_notes = self._fog_notes, []
        return identity + notes

    def _place_player(self, text: str, context: Any) -> None:
        """The player's line, for place names. A correction ("I didn't mean Balltime Keep, I meant V-A-L-T-H-E-I-M
        Keep") is kept, rewrites the misheard words in this conversation and is told to everyone present. A place
        name the game does not have gets an in-game prompt asking whether the player meant a real one."""
        from livingworld.grounding import correction as place_correction
        try:
            g = place_gazetteer()
            player = context.npcs_in_conversation.get_player_character()
            player_name = player.name if player else "The player"
            spoken = place_correction.parse(text, expecting=self._place_pending is not None)
            if spoken is not None and self._place_correct(spoken, player_name, context, g):
                return
            asked = None
            mentions = place_detect.find(text, self._ground_people(context), g)
            claimed: set[str] = set()
            if any(m.status == "unverified" for m in mentions):
                with self.store.reading() as db:      # someone's claim already ("the Beanery"): not a mishearing
                    claimed = set(place_claims.known_claim_keys(db)) | set(place_claims.corrections_on_timeline(db))
            for m in mentions:
                if m.status == "near" and m.place is not None:
                    key = ("near", m.name.lower())
                    if key not in self._place_told:
                        self._place_told.add(key)
                        self._place_notes.append(place_claims.near_note(m.name, m.place.name))
                    asked = (m.name, m.place.name)
                elif m.status == "unverified" and m.key not in claimed:
                    near = place_detect.suggest(m.name, g)
                    asked = (m.name, near.name if near is not None else None)
            if asked is not None:
                self._place_pending = asked
                self._place_hud.append(place_claims.hud_ask(*asked))
                logger.log(23, f"Living World grounding: the player said '{asked[0]}', not a known place"
                               + (f" (likely {asked[1]})" if asked[1] else "") + "; asked in game")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not read the player's line for place names; carrying on")

    def _place_correct(self, spoken: Any, player_name: str, context: Any, g: Any) -> bool:
        """Act on a spoken correction. False when it was not one after all ("I said hello to you")."""
        from livingworld.grounding import correction as place_correction
        place = place_correction.resolve(spoken, g)
        if place is not None:
            meant = place.name
        elif spoken.spelled and spoken.clear and len(spoken.spelled) >= 4:
            meant = spoken.meant          # a name the game does not have, but the player spelled it out
        else:
            return False
        heard = spoken.heard
        if not heard and self._place_pending is not None:
            heard = self._place_pending[0]
        if not heard:
            with self.store.reading() as db:
                row = db.execute("SELECT name FROM v_place_claim WHERE conv_id = ? ORDER BY claim_id DESC LIMIT 1",
                                 (self.conv_id,)).fetchone()
            heard = row[0] if row else None
        if not heard or place_detect.norm(heard) == place_detect.norm(meant):
            if spoken.heard is None and self._place_pending is None:
                return False
            self._place_pending = None
            self._place_hud.append(place_claims.hud_done(heard or meant, meant))
            return True
        with self.store.transaction() as db:
            rewritten = place_claims.record_correction(db, heard, meant, spoken.spelled, self.conv_id,
                                                       context.game_days)
        self._place_pending = None
        self._place_told.add(("near", heard.lower()))
        self._place_notes.append(place_claims.correction_note(player_name, heard, meant, spoken.spelled))
        self._place_hud.append(place_claims.hud_done(heard, meant))
        logger.log(23, f"Living World grounding: the player corrected '{heard}' to {meant}"
                       + (f" (spelled {spoken.spelled})" if spoken.spelled else "")
                       + f"; {rewritten} stored line(s) rewritten")
        return True

    def _ground_people(self, context: Any) -> set[str]:
        """Names of people (everyone in the world database and this conversation), read once per conversation."""
        if self._place_people is None:
            with self.store.reading() as db:
                names = [r[0] for r in db.execute("SELECT display_name FROM npc").fetchall()]
            names += [c.name for c in context.npcs_in_conversation.get_all_characters()]
            self._place_people = place_detect.people_keys(names)
        return self._place_people

    def _ground_line(self, npc_id: int, speaker: str, text: str, utt_id: int | None, context: Any) -> None:
        """An NPC named a place the game does not have: record it as their claim (grounding/claims.py) and tell the
        dialogue model, privately, on the player's next line."""
        try:
            started = time.perf_counter()
            g = place_gazetteer()
            location = str(getattr(context, "location", "") or "")
            settlement = g.settlement_for(location)
            people = self._ground_people(context)
            others = {c.ref_id: c for c in context.npcs_in_conversation.get_all_characters()
                      if not c.is_player_character and self._npc_ids.get(c.ref_id) not in (None, npc_id)}
            heard = [self._npc_ids[c.ref_id] for c in context.npcs_in_conversation.get_all_characters()
                     if c.ref_id in self._npc_ids]
            with self.store.transaction() as db:
                check = place_claims.check_line(db, text, npc_id, people, self.conv_id, utt_id, settlement, heard,
                                                context.game_days, g)
                origin_names = {r.origin_speaker_id: db.execute("SELECT display_name FROM npc WHERE npc_id = ?",
                                                                (r.origin_speaker_id,)).fetchone()[0]
                                for r in check.recorded}
            took = (time.perf_counter() - started) * 1000.0
            if took > 20:
                logger.log(23, f"Living World grounding: checking a line took {took:.0f} ms")
            for said, real in check.near:
                key = ("near", said.lower())
                if key not in self._place_told:
                    self._place_told.add(key)
                    self._place_notes.append(place_claims.near_note(said, real))
                    logger.log(23, f"Living World grounding: {speaker} said '{said}', taken as {real}")
            if not check.recorded:
                return
            speaker_ref = next((c.ref_id for c in context.npcs_in_conversation.get_all_characters()
                                if self._npc_ids.get(c.ref_id) == npc_id), None)
            real = place_claims.real_alternatives(g, settlement)
            for r in check.recorded:
                origin = origin_names.get(r.origin_speaker_id, speaker)
                logger.log(23, f"Living World grounding: {speaker} named '{r.name}', which the game does not have"
                               + (f" (repeating {origin})" if r.is_repeat and origin != speaker else "")
                               + f"; kept as {origin}'s claim (place_claim {r.claim_id})")
                self._place_notes.append(private_notes.PrivateNote(
                    place_claims.speaker_note(r.name, speaker, settlement, real, r.is_repeat, origin), speaker_ref))
                if not r.is_repeat:
                    for ref, c in others.items():
                        self._place_notes.append(private_notes.PrivateNote(
                            place_claims.listener_note(r.name, c.name, speaker, settlement), ref))
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check an NPC line for invented places; carrying on")

    @_never_raises
    def summary_place_guard(self, world_id: str, transcript: str, summary: str) -> str:
        """A new Mantella summary: every place name someone claimed in this conversation (or earlier) reads as
        their claim, not as a place (grounding/claims.py annotate)."""
        if not self.grounding or not summary:
            return summary
        store = self._store_for(world_id)
        with store.reading() as db:
            names, intents = (place_claims.claims_for_conversation(db, self.conv_id) if self.conv_id is not None
                              else ({}, {}))
            more, more_intents = place_claims.claims_on_timeline(db)
            fixed = place_claims.corrections_on_timeline(db)
        for k, v in more.items():
            names.setdefault(k, v)
            intents.setdefault(k, more_intents.get(k, "unknown"))
        out = place_claims.annotate(place_claims.apply_corrections(place_claims.unannotate(summary), fixed), names,
                                    None, intents)
        if out != summary:
            logger.log(23, "Living World grounding: marked invented place names in a new summary as claims")
        return out

    @_never_raises
    def summary_place_hint(self, world_id: str, transcript: str) -> str:
        """A line for Mantella's summary prompt naming the claimed places the transcript holds, if any."""
        if not self.grounding or not transcript:
            return ""
        store = self._store_for(world_id)
        with store.reading() as db:
            names, _ = place_claims.claims_on_timeline(db)
            if self.conv_id is not None:
                here, _ = place_claims.claims_for_conversation(db, self.conv_id)
                for k, v in here.items():
                    names.setdefault(k, v)
            fixed = place_claims.corrections_on_timeline(db)
        said = {k: v for k, v in names.items() if place_claims.repeats(transcript, [k])}
        misheard = {k: v for k, v in fixed.items() if place_claims.repeats(transcript, [k])}
        out = ""
        if misheard:
            out += ("\n\nThe player corrected misheard place names; write the real name: "
                    + "; ".join(f"'{k}' means {v}" for k, v in misheard.items()) + ".")
        if not said:
            return out
        listed = "; ".join(f"'{k}' (first said by {v})" for k, v in said.items())
        return out + ("\n\nThese place names were said in the conversation but do not exist in the game: " + listed +
                ". In the summary, write each one only as something its speaker claimed or suggested "
                "(\"Dirge suggested a place he called 'the Beanery'\"), never as a real place.")

    @_never_raises
    def summary_place_read(self, world_id: str, lines: list[str]) -> list[str] | None:
        """Summary lines as they go into a prompt: claimed place names read as claims (older files written before
        grounding, like the Dec 1 Beanery, are fixed here without touching the file). None: no change."""
        if not self.grounding or not lines:
            return None
        with self._store_for(world_id).reading() as db:
            names, intents = place_claims.claims_on_timeline(db)
            fixed = place_claims.corrections_on_timeline(db)
        # names wrongly marked as invented places before 2026-12-03 ("Jarl a place Anuriel called 'Laila
        # Law-Giver'") read as written, even in summary files not yet repaired
        out = [place_claims.annotate(place_claims.apply_corrections(place_claims.unannotate(line), fixed), names,
                                     None, intents) for line in lines]
        return out if out != lines else None

    def _ground_scan_once(self, store: WorldStore) -> None:
        """Scan NPC lines spoken before grounding existed, once per database (cursor in place_claim_scan), on a
        background thread in small batches so no conversation waits for it."""
        if not self.grounding or store.path in self._grounding_scanned:
            return
        self._grounding_scanned.add(store.path)

        def run() -> None:
            started, written = time.perf_counter(), 0
            try:
                while True:
                    with store.transaction() as db:
                        before = db.execute("SELECT COALESCE(MAX(last_utt_id), 0) FROM place_claim_scan").fetchone()[0]
                        written += place_claims.backfill(db, limit=400)
                        after = db.execute("SELECT COALESCE(MAX(last_utt_id), 0) FROM place_claim_scan").fetchone()[0]
                    if after == before:
                        break
                    time.sleep(0.01)    # let a conversation take the store lock between batches
                if written:
                    logger.log(23, f"Living World grounding: found {written} invented place name(s) in older lines "
                                   f"({time.perf_counter() - started:.1f} s)")
            except Exception:
                logger.exception("Living World: could not scan older lines for invented places; carrying on")

        if self.start_workers:
            import threading
            threading.Thread(target=run, name="lw-place-claims-scan", daemon=True).start()
        else:
            run()

    def _identity_check(self, sentence: Any) -> bool:
        """True when this NPC line has the speaker give another actor's name as their own (guard/identity_guard.py).
        The attempt is logged and stored, and the dialogue model is corrected on the player's next line."""
        context = self._context
        if (self.store is None or self.conv_id is None or context is None or sentence.is_narration
                or sentence.is_system_generated_sentence):
            return False
        text = (sentence.text or "").strip()
        speaker_id = self._npc_ids.get(sentence.speaker.ref_id)
        if not text or speaker_id is None:
            return False
        present = [self._npc_ids[c.ref_id] for c in context.npcs_in_conversation.get_all_characters()
                   if c.ref_id in self._npc_ids]
        with self.store.transaction() as db:
            claim = identity_guard.find_claim(db, speaker_id, text, present)
            if claim is None:
                return False
            identity_guard.record(db, claim, text, context.game_days, self.conv_id)
        key = (claim.claimant_id, claim.owner_id)
        if key not in self._identity_told:
            self._identity_told.add(key)
            self._identity_notes.append(identity_guard.correction(claim))
        return True

    def _fog_line_keys(self, sentence: Any, learn_names: bool = True) -> dict[str, Any]:
        """Names and places said in this NPC line: the player learns them as the line is spoken."""
        context = self._context
        text = (sentence.text or "").strip()
        keys: dict[str, Any] = {}
        if text and context is not None and context.npcs_in_conversation.get_player_character() is not None:
            player_p, present = self._fog_people(context)
            with self.store.transaction() as db:
                speaker = next((p for p in present if p.npc_id == self._npc_ids.get(sentence.speaker.ref_id)), None)
                if speaker is not None and learn_names:   # a false name claim teaches nobody anything
                    self._fog_note(fog_names.npc_line(db, speaker, text, present, player_p, context.game_days,
                                                      self.conv_id))
                    if self.guard_names:
                        for line in guard_names.npc_line(db, speaker.npc_id, text, [p.npc_id for p in present],
                                                         player_p.npc_id, context.game_days, self.conv_id):
                            logger.log(23, f"Living World guard names: {line}")
                    markers = fog_places.npc_line(db, text, speaker.npc_id, context.game_days, self.conv_id)
                    if markers:
                        keys[fog.KEY_FOG_MARKER_IDS] = [m.form_int for m in markers]
                        keys[fog.KEY_FOG_MARKER_PLUGINS] = [m.plugin for m in markers]
                        keys[fog.KEY_FOG_MARKER_NAMES] = [m.name for m in markers]
                        logger.log(23, f"Living World fog: {speaker.name} told the player about "
                                       + ", ".join(m.name for m in markers))
        if self._fog_reveal:
            keys[fog.KEY_FOG_REVEAL] = self._fog_reveal
            self._fog_reveal = []
        return keys

    def _guard_name_keys(self) -> dict[str, Any]:
        """Guards in this conversation the game should now show by their own name (livingworld/guard/names.py):
        each one once per conversation, keyed by the reference form ID exactly as the game sent it."""
        context = self._context
        if not self.guard_names or self.store is None or context is None:
            return {}
        ids: list[int] = []
        shown: list[str] = []
        try:
            people = [c for c in context.npcs_in_conversation.get_all_characters()
                      if not c.is_player_character and c.ref_id in self._npc_ids and c.ref_id in self._ref_raw]
            if not people:
                return {}
            player = context.npcs_in_conversation.get_player_character()
            player_id = self._npc_ids.get(player.ref_id) if player is not None else None
            with self.store.reading() as db:
                for c in people:
                    npc_id = self._npc_ids[c.ref_id]
                    name = guard_names.shown(db, npc_id, player_id, self._fog_active())
                    if name and self._guard_names_sent.get(npc_id) != name:
                        self._guard_names_sent[npc_id] = name
                        ids.append(self._ref_raw[c.ref_id])
                        shown.append(name)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not work out which guards to show by name; carrying on")
            return {}
        if not ids:
            return {}
        logger.log(23, f"Living World guard names: showing {', '.join(shown)}")
        return {guard_names.KEY_IDS: ids, guard_names.KEY_NAMES: shown}

    def _wants_a_word(self) -> str:
        """'Gerdur|Skyrim.esm|0x0001347C;...': people with work they would offer the player now."""
        if not (self.tasks or self.guard) or self.store is None or self._context is None:
            return ""
        try:
            scene = self._player_scene()
            ids = self._work_for(self.store).wants_a_word(scene) if scene and self.tasks else []
            if self.guard:
                guard_scene = self._guard_scene()
                ids += [i for i in (self._guard_for(self.store).wants_a_word(guard_scene) if guard_scene else [])
                        if i not in ids]
            rows = [self.store.query("SELECT display_name, plugin, base_form_id FROM npc WHERE npc_id = ?", (i,))
                    for i in ids]
            return ";".join(f"{r[0][0]}|{r[0][1]}|{r[0][2]}" for r in rows if r)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not list who wants a word; leaving it out")
            return ""

    # ---- body language (livingworld/bodylang) ----
    def _body_for(self, store: WorldStore) -> BodyLanguage:
        key = id(store)
        if key not in self._body:
            self._body[key] = BodyLanguage(store, peek=bool(self.peek))
        return self._body[key]

    def _body_lines(self, npc_id: int, name: str, now: float) -> list[str]:
        if not self.body_language or self.store is None:
            return []
        try:
            return self._body_for(self.store).prompt_lines(npc_id, name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not tell what an NPC noticed of body language; leaving it out")
            return []

    def body_events(self, context: Any) -> list[str]:
        """Body language noticed since the prompt was built, as in-game events on the player's next line.
        Each observation is told once: here, or in the prompt when a conversation starts."""
        if not self.body_language or self.store is None or context is None:
            return []
        try:
            now = context.game_days
            out = []
            for c in context.npcs_in_conversation.get_all_characters():
                if c.is_player_character:
                    continue
                npc_id = self._npc_ids.get(c.ref_id) or self._register(c, now)
                lines = self._body_for(self.store).prompt_lines(npc_id, c.name, now)
                out += private_notes.private([f"{c.name} noticed: {line}"
                                              if not (line.startswith("Because of this") or line.startswith(c.name))
                                              else line for line in lines], c.ref_id)
            if out:
                logger.log(23, "Living World body language: " + " / ".join(out))
            return out
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add body language events; leaving them out")
            return []

    def scene_notes(self, context: Any) -> list[str]:
        """A note on the player's line while someone in the conversation is in, or watching, an intimate scene.
        The prompt already says so, but far from the reply; without this the NPCs carried on with the earlier
        topic as if nothing were happening."""
        if not self.intimacy or self.store is None or context is None or not self._scenes_now:
            return []
        try:
            now = context.game_days
            out = []
            for c in context.npcs_in_conversation.get_all_characters():
                if c.is_player_character:
                    continue
                npc_id = self._npc_ids.get(c.ref_id) or self._register(c, now)
                line = intimate_scenes.turn_note(npc_id, c.name, self._scenes_now)
                if line:
                    out.append(private_notes.PrivateNote(line, c.ref_id))   # what this NPC is in, or can see
            return out
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add the intimate scene note; leaving it out")
            return []

    def _body_profiles(self) -> list[str]:
        if not self.body_language or self.store is None or self._context is None:
            return []
        try:
            now = self._context.game_days
            player = self._context.npcs_in_conversation.get_player_character()
            player_id = (self._npc_ids.get(player.ref_id) or self._register(player, now)) if player else None
            people = {}
            for c in self._context.npcs_in_conversation.get_all_characters():
                if not c.is_player_character:
                    people[self._npc_ids.get(c.ref_id) or self._register(c, now)] = c.name
            return self._body_for(self.store).profiles(people, player_id, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not work out body language profiles; the game keeps its last ones")
            return []

    # ---- personality profiles (livingworld/personality) ----
    def _personality_present(self, context: Any) -> tuple[dict[int, str], Any, int | None]:
        now = context.game_days
        player = context.npcs_in_conversation.get_player_character()
        player_id = (self._npc_ids.get(player.ref_id) or self._register(player, now)) if player else None
        present = {self._npc_ids.get(c.ref_id) or self._register(c, now): c.name
                   for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character}
        return present, player, player_id

    def _personality_started(self, context: Any) -> None:
        if self.personality is None:
            return
        try:
            present, _player, player_id = self._personality_present(context)
            with self.store.transaction() as db:
                self.personality.started(db, list(present), player_id, context.game_days, self.conv_id)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not bring personality profiles up to date; carrying on")

    def _personality_lines(self, npc_id: int, player_id: int | None, player_name: str, now: float) -> list[str]:
        if self.personality is None:
            return []
        try:
            with self.store.transaction() as db:
                return self.personality.standing(db, npc_id, player_id, player_name, now)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add personality lines; leaving them out")
            return []

    @_never_raises
    def personality_notes(self, text: str, context: Any) -> list[str]:
        """Notes for the AI on the player's line when it turns to romance, intimacy, touch or her preferences."""
        if self.personality is None or self.store is None or context is not self._context or not text:
            return []
        present, player, player_id = self._personality_present(context)
        if player_id is None:
            return []
        scenes = [(set(s.people), list(s.acts)) for s in self._scenes_now] if self.intimacy else []
        with self.store.transaction() as db:
            notes = self.personality.notes(db, text, present, player_id, player.name, context.game_days, scenes)
        return private_notes.reowned(notes, self._ref_ids())

    def _personality_heard(self, npc_id: int, text: str, context: Any) -> None:
        try:
            player = context.npcs_in_conversation.get_player_character()
            player_id = self._npc_ids.get(player.ref_id) if player else None
            if player_id is None:
                return
            with self.store.transaction() as db:
                self.personality.npc_said(db, npc_id, player_id, text, context.game_days, self.conv_id)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not note what an NPC told the player about herself; carrying on")

    # ---- senses: who is around, what they can see and hear (perception/senses.py, perception/overhear.py) ----
    def _nearby_senses(self) -> list | None:
        """The people near the player but not in the conversation, with line of sight and facing (newer game
        builds). None with the sense gate off."""
        if not self.senses or self._context is None:
            return None
        from livingworld.perception import senses
        try:
            entries = self._context.npcs_in_conversation.get_nearby_npcs()
        except AttributeError:
            return None
        return senses.nearby_from_context(entries)

    def _bystanders(self, db) -> list[tuple[int, str, Any, float]]:
        """Nearby adults not in the conversation whom the game reported line of sight for, as
        (npc_id, name, senses, attention factor). People never met before have no row yet and are skipped."""
        from livingworld.perception import senses
        from livingworld.social.traits import traits_of
        out = []
        in_talk = {c.name for c in self._context.npcs_in_conversation.get_all_characters()}
        for n in self._nearby_senses() or []:
            if not n.reported or n.name in in_talk:
                continue
            row = db.execute("SELECT npc_id FROM npc WHERE display_name = ? AND is_player = 0"
                             " ORDER BY npc_id DESC LIMIT 1", (n.name,)).fetchone()
            if row is None or is_child(db, row[0]):
                continue
            out.append((row[0], n.name, n.senses, senses.attention(traits_of(db, row[0]))))
        return out

    def _overheard(self, utt_id: int | None, speaker_id: int, speaker_name: str, text: str, context: Any) -> None:
        """One line was spoken: note what each bystander caught of it."""
        if not self.senses or utt_id is None or context is not self._context or self.conv_id is None:
            return
        try:
            with self.store.reading() as db:
                seq = db.execute("SELECT seq FROM utterance WHERE utt_id = ?", (utt_id,)).fetchone()
                people = self._bystanders(db)
            if seq and people:
                self._overhear.note(self.conv_id, seq[0], speaker_id, speaker_name, text, people)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not work out who overheard a line; carrying on")

    def _overheard_before_join(self, db, npc_id: int, name: str) -> list[str]:
        if not self.senses or self.conv_id is None:
            return []
        row = db.execute("SELECT joined_seq FROM participant WHERE conv_id = ? AND npc_id = ?",
                         (self.conv_id, npc_id)).fetchone()
        return self._overhear.join_lines(npc_id, name, row[0] if row else None)

    def _store_overheard(self, game_days: float | None) -> None:
        """The conversation closed: each bystander keeps one memory of what they overheard."""
        if not self.senses or self.conv_id is None:
            return
        try:
            from livingworld.perception import overhear
            with self.store.transaction() as db:
                row = db.execute("SELECT timeline_id, location, COALESCE(ended_gt, started_gt) FROM conversation"
                                 " WHERE conv_id = ?", (self.conv_id,)).fetchone()
                wrote = overhear.store_memories(db, self._overhear, self.conv_id, row[0], row[1],
                                                game_days if game_days is not None else row[2]) if row else {}
            if wrote:
                logger.log(23, f"Living World: {len(wrote)} bystander(s) overheard part of conversation "
                               f"{self.conv_id} (npc ids {sorted(wrote)})")
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not store what bystanders overheard; carrying on")

    def _guards_here(self, db, present: dict[int, str]) -> set[int]:
        """The people in this conversation who are guards: the game's word (IsGuard) or a guard career profile."""
        out: set[int] = set()
        if self._context is not None:
            for c in self._context.npcs_in_conversation.get_all_characters():
                f = self._guard_facts.get(c.ref_id)
                if f is not None and f.is_guard and c.ref_id in self._npc_ids:
                    out.add(self._npc_ids[c.ref_id])
        for npc_id in present:
            if db.execute("SELECT 1 FROM guard_profile WHERE npc_id = ?", (npc_id,)).fetchone():
                out.add(npc_id)
        return out

    def _noticed(self, npc_id: int, name: str, now: float, present: dict[int, str], player_id: int | None = None,
                 player_name: str | None = None) -> list[str]:
        try:
            with self.store.transaction() as db:
                scene_lines = []
                if self.decency and player_id is not None and npc_id != player_id:
                    told = decency.line(db, npc_id, name, player_id, player_name or "the player", now,
                                        thane_of=self._thane_hold(db, npc_id, player_id))
                    if told:
                        scene_lines.append(told)
                in_whiterun_now = side_jobs.in_whiterun(str(getattr(self._context, "location", "") or ""))
                if self.surrender and player_id is not None and npc_id != player_id:
                    begged = surrender.line(db, npc_id, name, player_id, player_name or "the player", now)
                    if begged:
                        scene_lines.append(begged)
                    if begged and name not in self._surrender_done and surrender.is_fresh(db, npc_id, player_id, now):
                        self._surrender_pending.add(name)   # her "I'll come along" fires Follow
                    if surrender.is_survivor(db, npc_id, player_id, now):
                        self._surrender_all.add(name)       # ...or after the player asked (also Unfollow)
                    if self.wingman:
                        wing = wingman.line(db, npc_id, name, player_id, player_name or "the player", present,
                                            self._guards_here(db, present), now)
                        if wing:
                            scene_lines.append(wing)
                    if self._desk is not None and in_whiterun_now and (npc_id in self._guards_here(db, present)
                                                                         or "guard" in name.lower()):
                        bolo = side_jobs.bolo_line(db, name, present, player_id, now)
                        if bolo:
                            scene_lines.append(bolo)
                    if self._desk is not None:
                        job_line = self._side_job_line(db, npc_id, name, player_id, player_name or "the player",
                                                       present, now)
                        if job_line:
                            scene_lines.append(job_line)
                if self.intimacy and self._scenes_now:
                    from livingworld.perception.attire import sex_of
                    from livingworld.intimacy.common import partner_in, partners_of
                    watched_by = set()
                    if self.confront:
                        for s in self._scenes_now:
                            if npc_id in s.people:
                                watched_by |= {w for w in s.seen_by if partner_in(db, w, [npc_id]) == npc_id}
                    scene_lines += intimate_scenes.lines_for(npc_id, name, self._scenes_now, present,
                                                             is_woman=sex_of(db, npc_id) == "female",
                                                             partners=partners_of(db, npc_id, self._scenes_now),
                                                             confront=self.confront, watched_by=watched_by)
                if self.confront and not is_child(db, npc_id):
                    scene_lines += confront.grievance_lines(db, npc_id, name, now, present)
                if self.intimacy and not is_child(db, npc_id):
                    from livingworld.intimacy import arousal, climax
                    with_player = any(npc_id in s.people and s.player_id is not None for s in self._scenes_now)
                    scene_lines += arousal.lines_for(db, npc_id, name, present, self._attire_now, with_player)
                    scene_lines += climax.lines_for(db, npc_id, name, now, present, self._attire_now)
                return (scene_lines + awareness.lines_for(db, npc_id, name, now, present, self._attire_now,
                                                          self._nearby_senses())
                        + self._overheard_before_join(db, npc_id, name))
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not work out what an NPC notices; leaving it out")
            return []

    # ---- background context preparation (group talk; dialogue/context_prep.py) ----
    def _prep_key(self, npc_id: int, now: float, player_id: int | None,
                  present: list[int]) -> "context_prep.PrepKey":
        return context_prep.PrepKey(id(self.store), self.store.active_timeline_id(), self.conv_id, npc_id,
                                    player_id, tuple(present), now)

    def _prepare_recall(self, key: "context_prep.PrepKey") -> Any:
        return recall_for(self.store, key.npc_id, key.now_gt, key.player_id, mark_rehearsed=False,
                          about_ids=list(key.present), current_conv_id=key.conv_id)

    def _prepared_recall(self, npc_id: int, now: float, player_id: int | None, present: list[int],
                         mark: bool) -> Any:
        """``recall_for`` for this NPC, or the copy read while the player was speaking when it is still exact."""
        prep = self._context_prep
        if prep is not None and prep.store is self.store and self.conv_id is not None:
            recall = prep.take(self._prep_key(npc_id, now, player_id, present))
            if recall is not None:
                if mark:
                    prep.quiet_write(lambda: mark_rehearsed_rows(self.store, recall, now))
                return recall
        return recall_for(self.store, npc_id, now, player_id, mark_rehearsed=mark, about_ids=present,
                          current_conv_id=self.conv_id)

    @_never_raises
    def player_turn_started(self, context: Any) -> None:
        """The mic opened for the player's line: in group talk, start reading each NPC's recall in the
        background. Nothing is prepared for an NPC the store has not seen yet (that needs a write)."""
        if not context_prep.enabled() or self.conv_id is None or context is not self._context or self.store is None:
            return
        chars = context.npcs_in_conversation
        if not chars.contains_multiple_npcs():
            return
        present: list[int] = []
        npcs: list[int] = []
        player_id = None
        for c in chars.get_all_characters():
            npc_id = self._npc_ids.get(c.ref_id)
            if npc_id is None:
                return
            if npc_id not in present:
                present.append(npc_id)
            if c.is_player_character:
                player_id = npc_id
            else:
                npcs.append(npc_id)
        if self._context_prep is None or self._context_prep.store is not self.store:
            if self._context_prep is not None:
                self._context_prep.close()
            self._context_prep = context_prep.ContextPrep(self.store, self._prepare_recall)
        now = context.game_days
        self._context_prep.begin([self._prep_key(n, now, player_id, present) for n in npcs])

    @_never_raises
    def cancel_context_prep(self) -> None:
        """The conversation ended: drop any snapshot, stop the worker thread and the write watch."""
        prep, self._context_prep = self._context_prep, None
        if prep is not None:
            prep.close()

    # ---- dialogue (called from ChatManager) ----
    @property
    def context(self) -> Any:
        return self._context

    def handles_turn(self, characters: Any) -> bool:
        """Living World generates the turn when a conversation with the player is open, and every turn of a
        social scene (NPCs talking among themselves after the player stepped back)."""
        if not (self.enabled and self.conv_id is not None and self._context is not None):
            return False
        if characters.contains_player_character():
            return True
        return self._scene_turn_ready()

    def _scene_turn_ready(self) -> bool:
        try:
            return self._scenes.is_active(self._context) and self._scenes._speaker is not None
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check the social scene; leaving the turn to Mantella")
            return False

    # ---- social scenes (livingworld/social/scenes) ----
    @_never_raises
    def scene_turn(self, npcs: list) -> Any:
        """Group talk: the plan for a social scene turn (the speaker the coordinator chose). None = not a scene."""
        if not self._scene_turn_ready():
            return None
        return self._scenes.turn_plan(npcs)

    @_never_raises
    def scene_next(self, context: Any) -> bool | None:
        """Mantella asks what happens next in a conversation without the player. None: not a scene (Mantella's own
        radiant behaviour); False: the scene is over; True: a speaker was chosen."""
        if context is not self._context or self.conv_id is None:
            return None
        return self._scenes.next_turn(context)

    @_never_raises
    def social_notes(self, text: str, context: Any) -> list[str]:
        """The player's line: a step back ("I'll leave you two to talk") starts a social scene once the NPCs answer."""
        if context is not self._context or self.conv_id is None or debug_lines.is_debug(text or ""):
            return []
        return self._scenes.step_back_note(text, context)

    @_never_raises
    def player_turn_keys(self) -> dict[str, Any]:
        """Extra keys for the player-talk reply (the NPCs have finished; the player's turn)."""
        return self._scenes.player_turn_keys()

    def run_turn(self, chat_manager: Any, messages: Any, characters: Any, queue: Any, actions: list,
                 tools: list | None, game: Any) -> None:
        if characters.contains_multiple_npcs():
            from livingworld.dialogue.group import GroupTurn
            GroupTurn(self).run(chat_manager, messages, characters, queue, actions, tools, game)
            return
        import asyncio
        import time
        from livingworld.dialogue import attribution
        # the one NPC in this conversation, never "the last NPC to arrive" (attribution.py)
        present = characters.get_non_player_characters()
        speaker = present[0] if len(present) == 1 else characters.last_added_character
        if attribution.has_foreign_lines(messages, speaker):
            # others spoke here and left: their lines keep their names instead of reading as this NPC's own
            messages = attribution.one_on_one_view(speaker, messages, self._context.config)
        started = time.perf_counter()
        status, error = "ok", None
        usage: list = []
        try:
            with self.usage_for(speaker) as usage:
                asyncio.run(chat_manager.process_response(speaker, queue, messages, characters, actions, tools, game))
        except Exception as e:
            status, error = "error", str(e)
            raise
        finally:
            self.record_dialogue_call(chat_manager, speaker, int((time.perf_counter() - started) * 1000), status, error,
                                      usage)

    @contextmanager
    def usage_for(self, speaker: Any) -> Iterator[list]:
        """Collect the LLM calls of one NPC's turn (AI cost logging), so ``record_dialogue_call`` can store them."""
        npc_id = None
        try:
            npc_id = self._npc_ids.get(speaker.ref_id)
        except Exception:
            pass
        with llm_usage.attribute(npc_id=npc_id, conv_id=self.conv_id, store=self.store), \
                llm_usage.collect() as records:
            yield records

    @_never_raises
    def record_dialogue_call(self, chat_manager: Any, speaker: Any, latency_ms: int, status: str,
                             error: str | None, usage: list | None = None) -> None:
        """One ``llm_request`` row per dialogue call, with the speaker, the rows their prompt held, and (AI cost
        logging) the tokens and cost of the streamed reply. Other calls of the turn (a tool-calling model) are
        stored as rows of their own."""
        import json
        npc_id = self._npc_ids.get(speaker.ref_id) or self._register(speaker, self._context.game_days)
        try:
            model = chat_manager._get_per_character_client(speaker).model_name
        except Exception:
            model = "unknown"
        usage = list(usage or [])
        replies = [r for r in usage if r.task == "dialogue"]
        others = [r for r in usage if r.task != "dialogue"]
        cost = llm_usage.combine(replies) if replies else None
        know_ids, mem_ids = self._last_recall.get(npc_id, ([], []))
        with self.store.transaction() as db:
            timeline = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
            trace = db.execute(
                "INSERT INTO decision_trace (timeline_id, npc_id, summary, inputs_json, game_time) VALUES (?,?,?,?,?)",
                (timeline, npc_id, f"dialogue prompt for {speaker.name}",
                 json.dumps({"know": know_ids, "mems": mem_ids}), self._context.game_days)).lastrowid
            insert_usage(db, timeline, "dialogue", str((cost or {}).get("model") or model or "unknown"), npc_id,
                         self.conv_id, trace, latency_ms, status, error, cost, "foreground")
        for rec in others:
            rec.npc_id = rec.npc_id or npc_id
            rec.conv_id = rec.conv_id or self.conv_id
        llm_usage.LEDGER.deliver(others)

    def promise_parser(self, actions: list, player_said: str | None = None) -> Any:
        """A reply parser that starts Sit / Drink when the NPC says they are about to (dialogue/promises.py),
        and asks the player before an NPC who agreed to go somewhere sets off (dialogue/trips.py)."""
        also = []
        if self._trips is not None:
            from src.actions.function_manager import FunctionManager
            also = [trips.TripWatcher(self._trips, actions, FunctionManager._actions.keys())]
        if self._undress is not None:
            from src.actions.function_manager import FunctionManager
            also.append(undress_words.UndressWatcher(self._undress, {getattr(a, "identifier", None) for a in actions}
                                                     | set(FunctionManager._actions.keys()),
                                                     gate=self._undress_gate, pronoun_of=self._undress_pronoun))
        if self.enabled and undress_words.dress_words_enabled():
            from src.actions.function_manager import FunctionManager
            also.append(undress_words.DressWatcher({getattr(a, "identifier", None) for a in actions}
                                                   | set(FunctionManager._actions.keys()),
                                                   player_said or self._player_said))   # "I'll get dressed now" -> Dress
        if self._desk is not None:
            from src.actions.function_manager import FunctionManager
            also.append(side_jobs.TravelWatcher(self._desk, FunctionManager._actions.keys()))
        if self.guard and enlist_words.enabled():
            from src.actions.function_manager import FunctionManager
            also.append(enlist_words.EnlistWatcher(actions, FunctionManager._actions.keys()))
        if self.guard and training_words.enabled():
            partners = self._guard_for(self.store).spar_partners
            if partners:
                also.append(training_words.SparWatcher(partners))
        if self._touch is not None:
            from src.actions.function_manager import FunctionManager
            also.append(touch_words.TouchWatcher(player_said or self._player_said,
                                                 {getattr(a, "identifier", None) for a in actions}
                                                 | set(FunctionManager._actions.keys())))
        if self.surrender and (self._surrender_pending or self._surrender_all):
            from src.actions.function_manager import FunctionManager
            also.append(surrender.FollowWatcher(self._surrender_pending, player_said or self._player_said,
                                                {getattr(a, "identifier", None) for a in actions}
                                                | set(FunctionManager._actions.keys()), self._surrender_done,
                                                self._surrender_all, self._surrender_sent))
        if not self.keep_promises and not also:
            return None
        return promises.make_parser(actions, keep_promises=self.keep_promises, also=also)

    @_never_raises
    def touch_notes(self, context: Any) -> list[str]:
        """What an NPC agreed to (or took back) since the player's last line, for the dialogue model (livingworld/touch)."""
        if self._touch is None or context is not self._context:
            return []
        return self._touch.take_notes()

    @_never_raises
    def undress_notes(self, text: str, context: Any) -> list[str]:
        """The player's answer to "Fralia is taking off her tunic. Let Fralia?", and any NPC who thought better
        of undressing because of her own limits, as notes for the dialogue model (dialogue/undress_words.py)."""
        if self._undress is None or context is not self._context:
            return []
        player = context.npcs_in_conversation.get_player_character()
        if player is not None:
            self._undress.player_name = player.name
        notes = self._undress.take_notes()
        note = self._undress.player_said(text.strip()) if text and text.strip() else None
        return notes + ([note] if note else [])

    def _undress_character(self, name: str) -> Any:
        if self._context is None:
            return None
        for c in self._context.npcs_in_conversation.get_all_characters():
            if c.name == name and not c.is_player_character:
                return c
        return None

    def _undress_pronoun(self, name: str) -> str:
        c = self._undress_character(name)
        gender = str(getattr(c, "gender", "") or "").strip().lower() if c is not None else ""
        if gender in ("female", "1"):
            return "her"
        if gender in ("male", "0"):
            return "his"
        return "their"

    def _undress_gate(self, name: str, part: str) -> str | None:
        """None when this NPC may take off ``part`` with the player watching, else why not. Never says yes
        for her: she already chose it in her own words; this only checks the limits nothing may override."""
        c = self._undress_character(name)
        if c is None or self.store is None or self._context is None:
            return "not in this conversation"
        now = self._context.game_days
        npc_id = self._npc_ids.get(c.ref_id) or self._register(c, now)
        player = self._context.npcs_in_conversation.get_player_character()
        player_id = (self._npc_ids.get(player.ref_id) or self._register(player, now)) if player is not None else None
        present = {self._npc_ids.get(x.ref_id) for x in self._context.npcs_in_conversation.get_all_characters()}
        with self.store.transaction() as db:
            return self._undress_limits(db, npc_id, player_id, present, part, now)

    def _undress_limits(self, db, npc_id: int, player_id: int | None, present: set, part: str, now: float) -> str | None:
        if is_child(db, npc_id):
            return "children are never undressed"
        if part not in undress_words.MAIN:
            return None
        if drink_state(db, npc_id, now).stage in ("drunk", "very drunk"):
            return "too drunk to choose that clearly"
        if self.personality is None:
            return None
        profile = self.personality.profiles(db, [npc_id], now).get(npc_id)
        if profile is None:
            return None
        boundaries = set(profile.get("boundaries") or [])
        if profile.get("intimacy_boundary") == "never":
            return "her own limit: no intimacy with anyone"
        if "not_with_strangers" in boundaries and player_id is not None:
            row = db.execute("SELECT familiarity FROM v_relationship WHERE from_id = ? AND to_id = ?",
                             (npc_id, player_id)).fetchone()
            if not row or (row[0] or 0.0) < undress_words.STRANGER_FAMILIARITY:
                return "her own limit: nothing intimate with someone she does not know well"
        if "no_public_affection" in boundaries:
            others = [i for i in self._attire_now if i not in present and not is_child(db, i)]
            if others:
                return "her own limit: not where other people can see"
        return None

    # ---- party command: a companion speaks for the player (dialogue/party.py) ----
    def _party_members(self, context: Any) -> dict[str, Any]:
        """Participants who may speak for the player: adults the game marks as following them or, when the game
        does not say (older scripts), active members of the player's squad. name -> Character."""
        npcs = context.npcs_in_conversation
        player = npcs.get_player_character()
        if player is None or self.store is None:
            return {}
        now = context.game_days
        player_id = self._npc_ids.get(player.ref_id) or self._register(player, now)
        out: dict[str, Any] = {}
        with self.store.reading() as db:
            squad = squad_service.active_squad(db, player_id) if self.squad else None
            in_squad = ({m.npc_id for m in squad_service.members(db, squad.squad_id, ("active",))}
                        if squad is not None else set())
            for c in npcs.get_non_player_characters():
                npc_id = self._npc_ids.get(c.ref_id)
                if npc_id is None or is_child(db, npc_id):
                    continue
                flag = party.follower_flag(c)
                if flag or npc_id in in_squad:
                    out[c.name] = c
        return out

    def _nearby_party(self, context: Any, present: set[str]) -> list[str]:
        """Followers near the player but not in the conversation (the game leaves children out of this flag)."""
        try:
            nearby = context.npcs_in_conversation.get_nearby_npcs()
        except AttributeError:
            return []
        return [n for n in party.nearby_followers(nearby) if n not in present]

    # ---- speaker attribution (dialogue/attribution.py) ----
    def _attribution_people(self, context: Any) -> list:
        npcs = context.npcs_in_conversation
        people = list(npcs.get_all_characters())
        try:
            people += [c for c in npcs.get_all_characters_since_start() if c not in people]
        except AttributeError:
            pass
        return people

    def _addressee(self, text: str, speaker: Any, context: Any) -> int | None:
        """Who a line was said to, as an npc id: a name used in direct address, else the conversational default
        (the player's line goes to the one NPC here, or the NPC they are answering; an NPC's line goes to the
        player). Never someone only mentioned, never someone only nearby."""
        from livingworld.dialogue import attribution
        try:
            npcs = context.npcs_in_conversation
            others = [c for c in npcs.get_all_characters() if not attribution.same_speaker(c, speaker)]
            target = next(iter(attribution.addressed_in(text or "", others)), None)
            if target is None:
                if getattr(speaker, "is_player_character", False):
                    present = npcs.get_non_player_characters()
                    target = present[0] if len(present) == 1 else next(
                        (c for c in present if c.name == self._last_npc_speaker), None)
                else:
                    target = npcs.get_player_character()
                    if target is None:
                        rest = [c for c in others if not c.is_player_character]
                        target = rest[0] if len(rest) == 1 else None
            if target is None:
                return None
            return self._npc_ids.get(target.ref_id) or self._register(target, context.game_days)
        except Exception:
            logger.exception("Living World: could not work out who a line was said to; stored without one")
            return None

    def _logged_turns(self, context: Any) -> list:
        """This conversation's lines as attributed turns, read from the utterance rows (the authoritative record)."""
        from livingworld.dialogue import attribution
        keys = {}
        for c in self._attribution_people(context):
            nid = self._npc_ids.get(c.ref_id)
            if nid is not None:
                keys[nid] = (attribution.speaker_key(c), c.name)
        rows = self.store.query("SELECT u.seq, u.speaker_id, n.display_name, u.text, u.game_time FROM utterance u"
                                " JOIN npc n ON n.npc_id = u.speaker_id WHERE u.conv_id = ? ORDER BY u.seq",
                                (self.conv_id,))
        return attribution.turns_from_rows(rows, keys, self.conv_id)

    def _check_attributions(self, text: str, speaker: Any, context: Any) -> None:
        """An NPC line that credits a statement to the wrong person: a note for that NPC alone next turn."""
        if not text or self.conv_id is None:
            return
        from livingworld.dialogue import attribution
        try:
            if not attribution._REPORT.search(text):
                return
            found = attribution.attributions_in(text, speaker, self._logged_turns(context),
                                                self._attribution_people(context))
            for a in found:
                note = attribution.correction_note(a)
                if note:
                    self._attribution_notes.append(private_notes.PrivateNote(note, speaker.ref_id))
                    logger.log(23, f"Living World: {speaker.name} credited \"{a.content}\" to {a.claimed_name};"
                                   f" it was {a.actual.speaker_name}")
        except Exception:
            logger.exception("Living World: could not check who a line credits; carrying on")

    @_never_raises
    def attribution_notes(self, context: Any) -> list[str]:
        """Corrections owed to NPCs who credited a statement to the wrong person (each private to that NPC)."""
        if context is not self._context:
            return []
        notes, self._attribution_notes = self._attribution_notes, []
        return notes

    @_never_raises
    def party_notes(self, text: str, context: Any) -> list[str]:
        """The player's line: hand the talking to a companion ("Lydia, take over") or take it back ("I'll handle
        this"). Returns the shared note everyone present hears, so each one's memory of the talk records it."""
        if not self.party or context is not self._context or self.conv_id is None or not text or not text.strip():
            return []
        if debug_lines.is_debug(text):
            return []
        npcs = context.npcs_in_conversation
        player = npcs.get_player_character()
        if player is None:
            return []
        floor = self._floor
        floor.player_turns += 1
        members = self._party_members(context)
        present = {c.name for c in npcs.get_non_player_characters()}
        others = [n for n in present if n not in members]
        candidates = list(members) + self._nearby_party(context, present)
        command = party.parse(text, candidates, others)
        if command is None:
            if floor.held:
                if party.addressed(text, floor.delegate):    # more instructions for her: she goes on
                    floor.hand_to(floor.delegate, floor.target, text, party.rounds(), floor.waiting_to_join)
                else:                                         # the player speaks for themselves this time
                    floor.plain_line, floor.rounds_left = True, 0
            return []
        if command.kind == "reclaim":
            if not floor.held:
                return []
            name = floor.delegate
            floor.take_back()
            logger.log(23, f"Living World party: {player.name} takes the talking back from {name}")
            return [party.reclaim_note(player.name, name)]
        target = command.target
        if target is None:
            last = self._last_npc_speaker
            target = last if last in others else (others[0] if others else None)
        if target is None:
            logger.log(23, f"Living World party: {command.name} was asked to speak, but there is nobody else to talk to")
            return []
        waiting = command.name not in members
        floor.hand_to(command.name, target, text, party.rounds(), waiting)
        logger.log(23, f"Living World party: {command.name} speaks for {player.name} to {target}"
                       + (" (calling her over first)" if waiting else ""))
        return [party.handover_note(player.name, command.name, target)]

    def _party_join_keys(self, sentence: Any) -> dict[str, Any]:
        """The companion asked to speak is nearby but not in the conversation: Mantella's AddToConversation, once,
        on the next line."""
        floor = self._floor
        if not self.party or not floor.held or not floor.waiting_to_join or floor.join_sent:
            return {}
        floor.join_sent = True
        actions = [a for a in (getattr(sentence, "actions", None) or []) if isinstance(a, dict)]
        return {comm_consts.KEY_ACTOR_ACTIONS: actions + [party.add_action(floor.delegate)]}

    def _party_ready(self, names: set[str]) -> bool:
        floor = self._floor
        if not floor.held or floor.delegate not in names or floor.target not in names:
            return False
        floor.waiting_to_join = False
        return True

    @_never_raises
    def party_continue(self, context: Any) -> str | None:
        """After a command the companion and the other person go on for a few exchanges without the player:
        the stand-in line for the next one, or None (the player speaks next)."""
        if not self.party or context is not self._context:
            return None
        floor = self._floor
        names = {c.name for c in context.npcs_in_conversation.get_non_player_characters()}
        if floor.rounds_left <= 0 or floor.plain_line or not self._party_ready(names):
            return None
        player = context.npcs_in_conversation.get_player_character()
        if player is None:
            return None
        floor.rounds_left -= 1
        return party.GOES_ON_LINE.format(delegate=floor.delegate, target=floor.target, player=player.name)

    @_never_raises
    def party_turn(self, npcs: list, player: Any, player_text: str) -> Any:
        """Group talk: who speaks this turn and what each is told (``group.GroupTurn``). None = no change."""
        if not self.party or self._context is None or player is None:
            return None
        floor = self._floor
        by_name = {c.name: c for c in npcs}
        members = self._party_members(self._context)
        if self._party_ready(set(by_name)) and not floor.plain_line:
            note = party.DELEGATE_NOTE if floor.brief else party.DELEGATE_GOES_ON
            notes = {floor.delegate: note.format(player=player.name, target=floor.target, name=floor.delegate,
                                                 brief=floor.brief.replace('"', "'")),
                     floor.target: party.TARGET_NOTE.format(delegate=floor.delegate, player=player.name)}
            floor.brief = ""   # told once; the exchanges after it carry on
            return party.TurnPlan([by_name[floor.delegate], by_name[floor.target]], notes, set())
        notes = {}
        if floor.held and floor.delegate in by_name:
            notes[floor.target] = party.TARGET_NOTE.format(delegate=floor.delegate, player=player.name) \
                if floor.target in by_name else ""
        followers = [c for c in npcs if c.name in members]
        rest = [c for c in npcs if c.name not in members]
        if not followers or not rest:
            return None
        named = [c for c in npcs if party.names_in(player_text, c.name) >= 0]
        first = min(named, key=lambda c: party.names_in(player_text, c.name)) if named else None
        if first is None:   # nobody named: the person the player is dealing with answers, not a follower
            first = next((c for c in rest if c.name == self._last_npc_speaker), rest[0])
        order = [first]
        mute: set[str] = set()
        every = party.interject_every()
        if every and first in rest and not named and not floor.held:
            since = floor.player_turns - floor.last_interject
            pick = self._interjector(followers, since, every, player_text, first.name) if self.initiative \
                else (followers[0], party.INTERJECT_NOTE.format(player=player.name)) if since >= every else None
            if pick is not None:
                follower, note = pick
                order.append(follower)
                mute.add(follower.name)
                notes[follower.name] = note.format(player=player.name) if "{player}" in note else note
                floor.last_interject = floor.player_turns
        return party.TurnPlan(order, {k: v for k, v in notes.items() if v}, mute)

    def _interjector(self, followers: list, since: int, every: int, player_text: str, speaking_to: str):
        """Companion initiative in someone else's conversation: which follower, if any, cuts in now, and their note.

        Each follower's own gap follows their initiative and interruptibility (an outspoken companion cuts in about
        twice as often as the base ``MANTELLA_LW_PARTY_INTERJECT``, a reserved one about half as often); among those
        due, the one the subject concerns most (their interests, willingness to challenge) speaks."""
        from livingworld.initiative.traits import ConversationalTraits
        from livingworld.initiative import history as IH
        book = self._initiative_service().traits
        heard = f"{player_text} {self._npc_last or ''}"
        best = None
        with self.store.reading() as db:
            for c in followers:
                npc_id = self._npc_ids.get(c.ref_id)
                bio, social = IH.bio_and_traits(db, npc_id)
                t: ConversationalTraits = book.lookup(c.name, social, bio or str(getattr(c, "bio", "") or ""),
                                                      who=str(getattr(c, "base_id", "") or c.name))
                own_gap = max(1, round(every * (1.7 - 0.9 * t.initiative - 0.6 * t.interruptibility)))
                if since < own_gap:
                    continue
                score = t.interruptibility + 0.5 * t.initiative + (0.4 if t.interested_in(heard) else 0.0) \
                    + 0.2 * t.challenge
                if best is None or score > best[0]:
                    best = (score, c, t)
        if best is None:
            return None
        _, c, t = best
        return c, party.interject_note(c.name, speaking_to, t.style_words(), t.sentences(), t.challenge,
                                       t.interested_in(heard))

    @_never_raises
    def trip_notes(self, text: str, context: Any) -> list[str]:
        """The player's answer to "Go with Alfhild to Battle-Born Farm?", as a note for the dialogue model."""
        if self._trips is None or context is not self._context or not text or not text.strip():
            return []
        player = context.npcs_in_conversation.get_player_character()
        if player is not None:
            self._trips.player_name = player.name
        here = str(getattr(context, "location", "") or "")
        if here:
            self._trips.here = here
        for c in context.npcs_in_conversation.get_all_characters():
            if not c.is_player_character:
                self._trips.learn_bio(c.name, str(getattr(c, "bio", "") or ""))   # "the farm" = her farm
        note = self._trips.player_said(text.strip())
        return [note] if note else []

    @_never_raises
    def side_job_notes(self, text: str, context: Any) -> list[str]:
        """The player sending a companion out stealing or flirting for coin, or picking a mark (social/side_jobs.py)."""
        if self._desk is None or context is not self._context or self.conv_id is None or not text or not text.strip():
            return []
        player = context.npcs_in_conversation.get_player_character()
        if player is None:
            return []
        player_id = self._npc_ids.get(player.ref_id) or self._register(player, context.game_days)
        others = [c for c in context.npcs_in_conversation.get_all_characters() if not c.is_player_character]
        notes = []
        with self.store.transaction() as db:
            for c in others:
                me = self._npc_ids.get(c.ref_id) or self._register(c, context.game_days)
                if is_child(db, me) or not wingman.is_wingman(db, me, player_id):
                    continue
                note = self._desk.player_said(db, text.strip(), me, c.name, player_id, len(others) == 1,
                                              str(getattr(context, "location", "") or ""), context.game_days)
                if note:
                    notes.append(note)
                    break
        return notes

    def _side_jobs_started(self, context: Any) -> None:
        """A job that happens as this conversation starts: the player covering for her, or a job that ran its course."""
        if self._desk is None:
            return
        try:
            player = context.npcs_in_conversation.get_player_character()
            if player is None:
                return
            present = {self._npc_ids[c.ref_id]: c.name for c in context.npcs_in_conversation.get_all_characters()
                       if c.ref_id in self._npc_ids and not c.is_player_character}
            with self.store.transaction() as db:
                self._desk.started(db, self._npc_ids[player.ref_id], present, context.game_days)
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not carry out a side job; carrying on")

    def _side_job_line(self, db, npc_id: int, name: str, player_id: int, player_name: str, present: dict[int, str],
                       now: float) -> str | None:
        if is_child(db, npc_id) or not wingman.is_wingman(db, npc_id, player_id):
            return None
        private = not [i for i in present if i not in (npc_id, player_id)]
        text, job = side_jobs.line(db, npc_id, name, player_id, player_name, private, self._desk.brought_up, now)
        if job is not None:
            self._desk.told[npc_id] = job
        cur = side_jobs.current(db, npc_id, now)
        if cur is not None and cur.stage == "scouting" and now >= cur.ready_gt and (private or self._desk.brought_up):
            self._desk.proposal(cur, name)
        return text

    def _side_job_records(self, raw: list[str]) -> None:
        """The game's ``job`` records: the dialogue choice asking for a job, picking a mark or calling it off,
        and what the game really took."""
        from livingworld.perception.records import _actor
        pipeline = PerceptionPipeline(self.store)
        for rec in raw:
            try:
                f = side_jobs.fields_of(rec)
                gt = float(f.get("gt") or 0)
                me = pipeline.identities.ensure_npc(_actor(f["actor"]).identity(), gt)
                player = pipeline.identities.ensure_npc(_actor(f["target"]).identity(), gt) if f.get("target") else None
                with self.store.transaction() as db:
                    if f.get("key") and db.execute("SELECT 1 FROM world_event WHERE game_key = ? AND type = ?",
                                                   (f["key"], side_jobs.EVENT)).fetchone():
                        continue
                    via = (f.get("via") or "").lower()
                    if via == "loot":
                        job = next((j for j in side_jobs.jobs(db, gt + 1.0, me) if str(j.job_id) == f.get("task")), None)
                        if job is not None:
                            side_jobs.record_loot(db, job, side_jobs.parse_loot(f.get("loot")),
                                                  int(float(f.get("gold") or 0)), gt, f.get("key"))
                        continue
                    if player is None or is_child(db, me) or not wingman.is_wingman(db, me, player):
                        continue
                    job = side_jobs.current(db, me, gt)
                    if via == "ask" and f.get("task") in (side_jobs.THEFT, side_jobs.FLIRT):
                        side_jobs.ask(db, me, player, f["task"], gt, f.get("loc"), f.get("key"))
                    elif via == "approve" and job is not None and job.stage == "scouting" and gt >= job.ready_gt:
                        pick = int(f.get("task") or 1) - 1
                        if 0 <= pick < len(job.marks):
                            side_jobs.approve(db, job, pick, gt)
                    elif via == "drop" and job is not None and job.stage in ("scouting", "approved"):
                        side_jobs.drop(db, job, gt)
            except Exception:
                self.errors += 1
                logger.exception(f"Living World: side job record not stored: {rec[:200]}")

    def reply_started(self) -> None:
        """A new NPC reply is being generated (the hand-back check counts replies)."""
        if self.turn_back:
            self._turn_back.start_reply()

    def trim_turn_back(self, content: Any) -> None:
        """Cut a repeated bare "How about you?" off the end of an NPC's spoken line (dialogue/turn_back.py)."""
        if not self.turn_back or getattr(content, "is_system_generated_sentence", True):
            return
        try:
            speaker = content.speaker
            if speaker is None or speaker.is_player_character:
                return
            text = content.text
            kept = self._turn_back.trim(speaker.name, text)
            if kept != text:
                logger.log(23, f"Living World: {speaker.name} handed the question back; {text.strip()!r} -> {kept.strip()!r}")
                content.text = kept
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check the line for a hand-back question; leaving it as it is")

    def _speech_words(self) -> speech_terms.Words:
        """The sure / priming / period word lists (speech/terms.py), with the player's words.txt."""
        path = None
        try:
            if self.store is not None:
                path = speech_audit.path_for(self.store.path)
        except Exception:
            path = None
        return speech_terms.words(path)

    def mic_prompt(self, prompt: str) -> str:
        """Whisper's hint before each turn, with the Skyrim words it should expect (MANTELLA_LW_SPEECH_PRIME=0 off)."""
        if not self.speech_prime or not prompt:
            return prompt
        try:
            extra = self._speech_words().prime_sentence(prompt)
            return f"{prompt} {extra}" if extra else prompt
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not add the Skyrim words to the mic hint; using Mantella's hint")
            return prompt

    def fix_period_words(self, content: Any) -> None:
        """Swap modern words ("okay", "mission", "intel") for Skyrim ones in an NPC's spoken line (speech/terms.py)."""
        if not self.period_words or getattr(content, "is_system_generated_sentence", True):
            return
        try:
            speaker = content.speaker
            if speaker is None or speaker.is_player_character:
                return
            text = content.text
            w = self._speech_words()
            named = w.fix_names(text) if (self.speech and speech_terms.sure_enabled()) else text
            fixed = w.fix_period(named)
            if fixed.strip() and fixed != text:
                logger.log(23, f"Living World: {speaker.name} kept to Skyrim words; {text.strip()!r} -> {fixed.strip()!r}")
                lead = text[:len(text) - len(text.lstrip())]
                tail = text[len(text.rstrip()):]
                content.text = lead + fixed.strip() + tail
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check the line for modern words; leaving it as it is")

    def summary_words(self, summary: str) -> str:
        """A new conversation summary with Skyrim names spelled right and modern words swapped out."""
        if not summary:
            return summary
        try:
            w = self._speech_words()
            out = w.fix_names(summary) if (self.speech and speech_terms.sure_enabled()) else summary
            return w.fix_period(out) if self.period_words else out
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not check the summary's words; keeping it as written")
            return summary

    def voice_allowed(self, character: Any) -> bool:
        """False if this NPC's bound voice differs from the voice Mantella is about to use.

        If the game itself now gives the actor another voice type (a leveled guard rebuilt after a
        cell reset), the binding follows the game instead (see ``IdentityRegistry.bind_voice``).
        """
        if not self.enabled or self.store is None or character.is_player_character:
            return True
        try:
            npc_id = self._npc_ids.get(character.ref_id)
            if npc_id is None:
                return True
            rows = self.store.query(
                "SELECT voice_model, game_voice_type FROM voice_binding WHERE npc_id = ?", (npc_id,))
            if not rows:
                return True
            bound, bound_type = rows[0][0], rows[0][1]
            game_type = getattr(character, "in_game_voice_model", None)
            if game_voice_changed(bound_type, game_type):
                IdentityRegistry(self.store).bind_voice(
                    npc_id, character.tts_service or self.default_tts_service, character.tts_voice_model,
                    game_type, self._voice_rebind_time())
                logger.info(f"Living World: {character.name} now speaks with the game voice type {game_type} "
                            f"(was {bound_type}); their voice follows the game: '{character.tts_voice_model}'")
                return True
        except Exception:
            logger.exception("Living World: voice check failed; allowing the line")
            return True
        if bound != character.tts_voice_model:
            self.errors += 1
            logger.error(f"Living World: refused to voice {character.name} with '{character.tts_voice_model}'; "
                         f"their voice is bound to '{bound}'. No audio was made for this line. To change the voice on "
                         f"purpose, delete the voice_binding row for npc_id {npc_id}.")
            return False
        return True

    def _voice_rebind_time(self) -> float:
        """Game time for a voice rebound mid-conversation: when the open conversation started."""
        if self.conv_id is not None:
            started = self.store.scalar("SELECT started_gt FROM conversation WHERE conv_id = ?", (self.conv_id,))
            if started is not None:
                return float(started)
        return 0.0

    def wait_for_jobs(self) -> int:
        """Run every due job now, on this thread. Returns how many ran."""
        return sum(worker.run_pending() for worker in self._workers.values())

    def stop(self) -> None:
        for worker in self._workers.values():
            worker.stop()
        if self.perf_monitor:
            self.perf_monitor.stop()

    # ---- internals ----
    def _store_for(self, world_id: str) -> WorldStore:
        if world_id not in self._stores:
            store = WorldStore.for_world(self.save_folder, world_id)
            self._stores[world_id] = store
            worker = JobWorker(store, lambda kind, payload, store=store: self._run_job(store, kind, payload))
            self._workers[world_id] = worker
            try:   # conversations whose extraction learned nothing (the old reply cap) get one more go
                queued = backfill.queue_backfill(store)
                if queued:
                    logger.log(23, f"Living World: queued {queued} past conversations to extract memories from again")
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not queue the memory backfill; carrying on")
            try:   # a change row with a dimension v_relationship does not read would vanish without a word
                from livingworld.social.relationship_dims import unknown_dimensions
                with store.reading() as db:
                    unknown = unknown_dimensions(db)
                if unknown:
                    logger.warning(f"Living World: relationship changes use dimensions nothing reads: {unknown}")
            except Exception:
                logger.exception("Living World: could not check relationship dimensions; carrying on")
            self._ground_scan_once(store)   # older lines' invented places (grounding/claims.py backfill)
            if self.start_workers:
                worker.start()
            self._usage_store = store
            if llm_usage.enabled():   # AI cost logging: records go to the world that is open (perf/llm_usage.py)
                llm_usage.LEDGER.set_sink(self._store_usage)
        return self._stores[world_id]

    def _store_usage(self, records: list) -> None:
        """Write finished LLM calls (``llm_usage.UsageRecord``) to ``llm_request`` of their world: the one the
        call was attributed to, else the world in play."""
        for rec in records:
            store = rec.store or self.store or getattr(self, "_usage_store", None)
            if store is None:
                continue
            with store.transaction() as db:
                insert_usage(db, store.active_timeline_id(), rec.task, rec.model, rec.npc_id, rec.conv_id,
                             None, rec.latency_ms, rec.status, rec.error,
                             {"prompt_tokens": rec.prompt_tokens, "completion_tokens": rec.completion_tokens,
                              "cached_tokens": rec.cached_tokens, "estimated": int(rec.estimated),
                              "cost_usd": rec.cost_usd, "cost_source": rec.cost_source}, rec.lane, rec.at,
                             job_id=rec.job_id)

    def _run_job(self, store: WorldStore, kind: str, payload: dict[str, Any]) -> None:
        conv = payload.get("conv_id") if isinstance(payload, dict) else None
        with llm_usage.attribute(task="diary" if kind == diary.JOB else "extract", store=store,
                                 conv_id=conv if isinstance(conv, int) else None):
            self._run_job_inner(store, kind, payload)

    def _run_job_inner(self, store: WorldStore, kind: str, payload: dict[str, Any]) -> None:
        if kind == diary.JOB:
            if self.complete is None:
                raise RuntimeError("no LLM attached for the diary")
            diaries.write_entry(store, self.complete, payload)
            return
        if kind != EXTRACT_JOB:
            raise ValueError(f"unknown job kind {kind}")
        if self.complete is None:
            raise RuntimeError("no LLM attached for extraction")
        Extractor(store, self.complete).extract_conversation(payload["conv_id"], bool(payload.get("backfill")))

    def _close(self, game_days: float | None) -> None:
        if game_days is None:
            game_days = self.store.scalar(
                "SELECT COALESCE(MAX(game_time), (SELECT started_gt FROM conversation WHERE conv_id = ?))"
                " FROM utterance WHERE conv_id = ?", (self.conv_id, self.conv_id))
        self._store_running_scenes()
        if self._desk is not None and self._desk.told:
            try:
                with self.store.transaction() as db:
                    spoke = {r[0] for r in db.execute(
                        "SELECT DISTINCT speaker_id FROM utterance WHERE conv_id = ?", (self.conv_id,)).fetchall()}
                    self._desk.closed(db, game_days, spoke)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not mark a side job as reported; carrying on")
        ConversationLog(self.store).close(self.conv_id, game_days)
        self._store_overheard(game_days)
        if familiarity.enabled():
            try:
                with self.store.transaction() as db:
                    player = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
                    grew = familiarity.after_talk(db, self.conv_id, player[0]) if player else {}
                if grew:
                    logger.log(23, f"Living World: familiarity after the talk: {grew}")
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not add familiarity after the talk; carrying on")
        if self.personality is not None:
            try:
                with self.store.transaction() as db:
                    spoke = [r[0] for r in db.execute(
                        "SELECT DISTINCT p.npc_id FROM participant p JOIN npc n ON n.npc_id = p.npc_id"
                        " WHERE p.conv_id = ? AND n.is_player = 0", (self.conv_id,)).fetchall()]
                    self.personality.ended(db, spoke, game_days, self.conv_id)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not update personality profiles; carrying on")
        if self.tasks:
            try:
                declined = self._work_for(self.store).conversation_closed(game_days)
                if declined:
                    logger.log(23, f"Living World work: offers not taken up: tasks {declined}")
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not close task offers")
        logger.log(23, f"Living World: conversation {self.conv_id} closed at game day {game_days:.2f}")
        if self.store.scalar("SELECT COUNT(*) FROM utterance WHERE conv_id = ?", (self.conv_id,)):
            JobQueue(self.store).enqueue(EXTRACT_JOB, {"conv_id": self.conv_id}, f"extract:conv:{self.conv_id}")
            if self.diary:
                try:
                    self._queue_diaries(game_days)
                except Exception:
                    self.errors += 1
                    logger.exception("Living World: could not queue the diary entries; carrying on")
            for world_id, store in self._stores.items():
                if store is self.store:
                    self._workers[world_id].notify()
        self.conv_id = None
        self._context = None

    def _store_running_scenes(self) -> None:
        """Scenes the last snapshot showed still running: stored now, marked ongoing, because the game only sends
        a scene's end record with its next request, and that may not come (2026-11-11: the second scene with
        Gisli ran 17:00-17:09 after the last conversation and was never stored). The end record, if it does come,
        completes the stored event (``intimacy/scenes.record_scene``)."""
        records, self._scene_records = self._scene_records, []
        if not self.intimacy or self.store is None or not records:
            return
        try:
            pipeline = PerceptionPipeline(self.store)
            stored = 0
            for record in self._scene_seers.open_records(records):
                outcome = intimate_scenes.record_scene(pipeline, record, ongoing=True)
                stored += outcome.event_id is not None and not outcome.duplicate
            if stored:
                self._social_for(self.store).appraise_new()
        except Exception:
            self.errors += 1
            logger.exception("Living World: could not store a scene still running at the end of the conversation")

    def is_companion(self, character: Any) -> bool:
        """The player's follower (the game says so) or an active member of their squad: someone walking with the
        player, who hears a conversation from its start even when Mantella adds them late (memory/provenance.py)."""
        if character is None or getattr(character, "is_player_character", False):
            return False
        if self._followers.get(getattr(character, "ref_id", None)):
            return True
        if not self.squad or self.store is None:
            return False
        npc_id = self._npc_ids.get(getattr(character, "ref_id", None))
        if npc_id is None:
            return False
        try:
            with self.store.reading() as db:
                squad = squad_service.squad_of(db, npc_id)
                return squad is not None and any(m.npc_id == npc_id and m.status == "active"
                                                 for m in squad_service.members(db, squad.squad_id))
        except Exception:
            logger.exception("Living World: could not read squad membership; treating as not a companion")
            return False

    def hears_whole_conversation(self, character: Any) -> bool:
        """A companion (follower or squad member) heard the conversation from its start, even when Mantella added
        them late (memory/provenance.py); everyone else hears only what was said while they were there."""
        from livingworld.memory import provenance
        return provenance.enabled() and self.is_companion(character)

    def _sync(self, context: Any) -> None:
        log = ConversationLog(self.store)
        now_present: set[int] = set()
        from livingworld.memory import provenance
        for character in context.npcs_in_conversation.get_all_characters():
            npc_id = self._npc_ids.get(character.ref_id) or self._register(character, context.game_days)
            now_present.add(npc_id)
            log.add_participant(self.conv_id, npc_id,
                                from_start=provenance.enabled() and self.is_companion(character))
            if character.ref_id in self._fog_labels:
                with self.store.transaction() as db:
                    fog_names.set_label(db, npc_id, self._fog_labels[character.ref_id])
        for npc_id in self._present - now_present:
            log.mark_left(self.conv_id, npc_id)
        self._present = now_present

    def _rebind(self, raws: list[str]) -> None:
        from src.conversation.conversation_log import conversation_log
        for raw in raws:
            try:
                record = rebind.parse(raw)
                if record is None:
                    continue
                rebind.apply(self.store, record)
                rebind.copy_mantella_folder(conversation_log.game_path, getattr(self, "_world_id", None), record)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not carry an NPC over to their new reference; carrying on")

    def _register(self, character: Any, game_time: float) -> int:
        identity = self._identities.get(character.ref_id) or self._identity_from_character(character)
        registry = IdentityRegistry(self.store)
        npc_id = registry.ensure_npc(identity, game_time, race=character.race, sex=character.gender,
                                     is_generic=character.is_generic_npc,
                                     voice=getattr(character, "in_game_voice_model", None))
        if not character.is_player_character:
            try:
                registry.bind_voice(npc_id, character.tts_service or self.default_tts_service, character.tts_voice_model,
                                    character.in_game_voice_model, game_time)
            except VoiceBindingConflict as e:
                self.errors += 1
                logger.error(f"Living World: {character.name}: {e}")
        self._npc_ids[character.ref_id] = npc_id
        if character.ref_id in self._fog_labels:
            with self.store.transaction() as db:
                fog_names.set_label(db, npc_id, self._fog_labels[character.ref_id])
        if not character.is_player_character and getattr(character, "bio", None):
            self._bios[npc_id] = str(character.bio)
            try:
                with self.store.transaction() as db:
                    seed_traits_from_bio(db, npc_id, character.bio, game_time)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not read traits from a bio; carrying on")
        if self.guard and not character.is_player_character:
            try:
                self._guard_for(self.store).note(npc_id, self._guard_facts.get(character.ref_id), game_time)
            except Exception:
                self.errors += 1
                logger.exception("Living World: could not note a guard; carrying on")
        return npc_id

    @staticmethod
    def _identity_from_character(character: Any) -> ActorIdentity:
        # Only reached if the request's actor list was not seen first (should not happen in the game).
        base = FormId("unknown", "0x00" + character.base_id, character.base_id)
        ref = FormId("unknown", "0x00" + character.ref_id, character.ref_id)
        return ActorIdentity(character.name, base, ref, character.is_player_character)
