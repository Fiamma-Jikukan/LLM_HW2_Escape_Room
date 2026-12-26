"""Game content: the story, the three stations, their puzzles, solutions and graded hints.

This module is the seed data for the SQLite database (see db.init_db). Some fields are shown to the player or
given to the language model, and some stay in code only:

- Given to the model through get_scene: title, location, description, character name/role/persona, puzzle prompt.
- Never given to the model: solution, accepted answers, overlay values, audio script. The model cannot reveal what
  it never receives, so the player has to combine the picture and the voice message themselves.
- Hints are released one at a time by get_hint, in level order.

The clue values that decide a puzzle (numbers, symbols, labels) are not left to the image model. They live in
`overlay` and are drawn onto the generated illustration with PIL, so they are exact and always readable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Station:
    """One station of the game. See the module docstring for which fields the model may see."""

    id: int
    position: int
    slug: str
    title: str
    location: str
    description: str
    character_name: str
    character_role: str
    character_persona: str
    puzzle_prompt: str
    solution: str
    accepted_answers: tuple[str, ...]
    success_text: str
    image_prompt: str
    overlay: dict[str, Any]
    audio_speaker: str
    audio_voice: str
    audio_style: str
    audio_script: str
    visual_clue: str
    audio_clue: str
    hints: tuple[str, ...] = field(default_factory=tuple)


def normalize_answer(text: str) -> str:
    """Reduce an answer to lowercase letters and digits so formatting differences don't matter.

    "1-6-4", "1 6 4" and "164" all become "164"; "The Team Lumen!" becomes "teamlumen".
    A leading "the" is dropped.
    """
    tokens = re.findall(r"[a-z0-9]+", text.casefold())
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    return "".join(tokens)


STORY_TITLE = "The Vanished Prototype"

STORY_INTRO = (
    "It is the evening of the final-project showcase. An hour before judging, Aurora, the robotics team's "
    "prototype guide robot, disappears from the robotics lab. Its padded case is still on the bench, empty. "
    "Professor Lindqvist asks you to find Aurora before the judges arrive. The trail starts in the library, "
    "where a strange voicemail came in on the returns-desk line."
)

STORY_FINALE = (
    "You lift the tablecloth at booth D, and Aurora's blue status light blinks back at you. Theo from Team "
    "Lumen steps forward, red-faced: their own robot's motor driver burned out that afternoon, so he 'borrowed' "
    "Aurora to swap parts during the demo and meant to return it before judging. Professor Lindqvist sends "
    "Aurora back to its team just in time, gives Team Lumen a short extension, and thanks you for saving the "
    "showcase."
)

STATIONS: tuple[Station, ...] = (
    Station(
        id=1,
        position=1,
        slug="library",
        title="The Returns Desk",
        location="Campus library, returns desk",
        description=(
            "Warm lamps light the quiet library. Next to the returns desk stands a wooden cart with four books "
            "returned this evening, one each with a red, blue, green and yellow spine. Ms. Okafor has already "
            "filled in the return slip that tells her which shelf each book goes back to. An answering machine "
            "on the desk is blinking: a voicemail came in on the returns line an hour ago."
        ),
        character_name="Ms. Okafor",
        character_role="head librarian",
        character_persona=(
            "Precise, kind and a little dry; proud of her shelving system. She heard that a key card may be "
            "hidden in one of the returned books, but the voicemail went to the machine while she was busy and "
            "she hasn't listened to it properly. She will search exactly one shelf, and only once the player "
            "tells her the shelf number. She does not know which book or shelf it is."
        ),
        puzzle_prompt="Which shelf number should Ms. Okafor search for the hidden key card?",
        solution="27",
        accepted_answers=("27", "shelf 27", "twenty seven", "twentyseven", "shelf twenty seven"),
        success_text=(
            "Ms. Okafor pulls the green book from shelf 27. Tucked inside the back cover is a spare key card "
            "for the computer lab, labelled 'Lab 2'. Whoever took Aurora went through there."
        ),
        image_prompt=(
            "A cozy university library at evening. In the foreground, a wooden book return cart holding four "
            "plain hardcover books standing upright, with red, blue, green and yellow spines. An old answering "
            "machine with a blinking light on the returns desk. Warm lamp light, tall shelves in the background, "
            "detailed storybook illustration style. Keep the lower-right corner of the picture calm and simple. "
            "Absolutely no text, letters, numbers, labels or signs anywhere in the image."
        ),
        overlay={
            "type": "swatch_list",
            "title": "RETURN SLIP",
            "anchor": "bottom-right",
            "items": [
                {"color": "#c0392b", "label": "Red spine", "value": "Shelf 14"},
                {"color": "#2e6fd8", "label": "Blue spine", "value": "Shelf 3"},
                {"color": "#2e9e4f", "label": "Green spine", "value": "Shelf 27"},
                {"color": "#e1b12c", "label": "Yellow spine", "value": "Shelf 8"},
            ],
        },
        audio_speaker="Voicemail from Theo (returns-desk line)",
        audio_voice="Puck",
        audio_style="hurried, slightly nervous young man, speaking quietly",
        audio_script=(
            "Hey Priya, it's Theo. I think I dialled the library by mistake, but whatever, listen. I hid the "
            "spare lab key card inside the book with the green spine on the returns cart. Once it's shelved, "
            "check the return slip for its shelf number. Don't tell anyone, okay? Bye."
        ),
        visual_clue="The return slip links each spine colour to a shelf number (red 14, blue 3, green 27, yellow 8).",
        audio_clue="The voicemail says the key card is in the book with the green spine.",
        hints=(
            "The voicemail on the answering machine mentions one particular book. Listen for which one.",
            "The return slip in the picture tells you which shelf each book goes to, by spine colour.",
            "Find the spine colour from the voicemail on the return slip, and tell Ms. Okafor that shelf number.",
        ),
    ),
    Station(
        id=2,
        position=2,
        slug="computer-lab",
        title="The Locked Cabinet",
        location="Computer lab 2",
        description=(
            "Rows of humming workstations glow in the dim computer lab. In the corner stands a steel cabinet "
            "holding the security camera recorder, locked with a three-digit keypad. On the whiteboard someone "
            "has drawn a legend of three symbols, each with a digit. Dev's phone, lying on a desk, still shows "
            "an unplayed voice message from night security."
        ),
        character_name="Dev",
        character_role="lab system administrator",
        character_persona=(
            "Friendly, sleep-deprived and full of tech jargon; worried about the showcase. He asked night "
            "security to reset the cabinet PIN this afternoon and hasn't listened to the guard's message yet. "
            "He thinks the whiteboard legend is the security team's way of writing PINs without writing the "
            "digits in order. He does not know the PIN and will only enter a code the player gives him."
        ),
        puzzle_prompt="What three-digit PIN opens the camera recorder cabinet?",
        solution="164",
        accepted_answers=("164", "one six four", "pin 164", "code 164"),
        success_text=(
            "The keypad beeps and the cabinet swings open. On the recorder, Dev finds footage from 18:55: a "
            "figure in a hoodie carries a large box out of the robotics lab and heads toward the demo hall."
        ),
        image_prompt=(
            "A dim university computer lab at night, rows of glowing workstations, a steel security cabinet "
            "with a small keypad in the corner, a large blank whiteboard on the wall, a smartphone lying on a "
            "desk. Cool blue light, detailed storybook illustration style. Keep the lower-right corner of the "
            "picture calm and simple. Absolutely no text, letters, numbers, symbols or signs anywhere in the "
            "image, and the whiteboard must be empty."
        ),
        overlay={
            "type": "symbol_legend",
            "title": "WHITEBOARD",
            "anchor": "bottom-right",
            "items": [
                {"symbol": "star", "value": "4"},
                {"symbol": "moon", "value": "1"},
                {"symbol": "bolt", "value": "6"},
            ],
        },
        audio_speaker="Voice message from Rosa (night security)",
        audio_voice="Kore",
        audio_style="calm, businesslike security guard",
        audio_script=(
            "Dev, it's Rosa from night security. I reset the camera cabinet PIN like you asked. Enter the "
            "symbols from the whiteboard in this order: moon, then bolt, then star. And please don't write the "
            "digits down this time."
        ),
        visual_clue="The whiteboard legend gives each symbol a digit (star 4, moon 1, bolt 6).",
        audio_clue="Rosa's message gives the order of the symbols: moon, bolt, star.",
        hints=(
            "The whiteboard legend turns each symbol into a digit.",
            "Rosa's voice message tells you the order in which the symbols must be entered.",
            "Replace each symbol, in Rosa's order, with its digit from the whiteboard, and enter the three "
            "digits together.",
        ),
    ),
    Station(
        id=3,
        position=3,
        slug="demo-hall",
        title="The Showcase Floor",
        location="Demo hall",
        description=(
            "The demo hall buzzes as teams set up their booths under string lights. A floor plan near the "
            "entrance shows the five booths, A to E, with each team's name. Professor Lindqvist is pacing by "
            "the stage. A cleaning cart stands nearby, and the janitor, Sam, has recorded a short statement for "
            "the professor on his phone."
        ),
        character_name="Professor Lindqvist",
        character_role="showcase organiser and robotics professor",
        character_persona=(
            "Brisk, fair and under pressure, with a dry sense of humour. She has seen the camera footage of "
            "the box heading here and wants to know exactly which team's booth to check before she accuses "
            "anyone. She has not listened to Sam's statement. She does not know which booth it is and will only "
            "act on a team name or booth letter that the player gives her."
        ),
        puzzle_prompt="Which team's booth was the box carried out of? Name the team (or its booth letter).",
        solution="Team Lumen",
        accepted_answers=("team lumen", "lumen", "booth d", "lumen booth d", "team lumen booth d"),
        success_text=(
            "Professor Lindqvist walks straight to booth D, Team Lumen's booth, and lifts the tablecloth."
        ),
        image_prompt=(
            "A university demo hall during setup for a project showcase, several booths with tablecloths and "
            "laptops, string lights overhead, a small stage, a cleaning cart, a few students setting up. "
            "Lively evening atmosphere, detailed storybook illustration style. No doors, exit signs or boxes in "
            "view. Keep the lower-right corner of the picture calm and simple. Absolutely no text, letters, "
            "numbers, labels or signs anywhere in the image."
        ),
        overlay={
            "type": "floor_plan",
            "title": "FLOOR PLAN",
            "anchor": "bottom-right",
            "booths": [
                {"id": "A", "team": "Nimbus"},
                {"id": "B", "team": "Quartz"},
                {"id": "C", "team": "Ember"},
                {"id": "D", "team": "Lumen"},
                {"id": "E", "team": "Vector"},
            ],
            "fire_exit_beside": "D",
        },
        audio_speaker="Statement from Sam (janitor)",
        audio_voice="Charon",
        audio_style="slow, thoughtful older man",
        audio_script=(
            "This is Sam, the janitor. Around seven, I was mopping by the fire exit. I saw someone in a hoodie "
            "carry a big box into the booth right next to the fire exit, and slide it under the tablecloth. "
            "I didn't see their face. That's all I know."
        ),
        visual_clue="The floor plan shows booths A to E with team names, and the fire exit next to booth D.",
        audio_clue="Sam saw the box go into the booth right next to the fire exit.",
        hints=(
            "The floor plan shows every team's booth, and one more important landmark.",
            "Sam describes where the box went relative to something you can find on the floor plan.",
            "Find the fire exit on the floor plan. The booth right beside it belongs to the team you need.",
        ),
    ),
)


def validate_content(stations: tuple[Station, ...] = STATIONS) -> None:
    """Raise ValueError if the content breaks a rule the game relies on."""
    if len(stations) != 3:
        raise ValueError(f"expected 3 stations, found {len(stations)}")
    if sorted(s.position for s in stations) != list(range(1, len(stations) + 1)):
        raise ValueError("station positions must be 1..N with no gaps or repeats")
    if len({s.id for s in stations}) != len(stations):
        raise ValueError("station ids must be unique")
    for s in stations:
        if len(s.hints) < 2:
            raise ValueError(f"station {s.id} needs at least 2 hints")
        accepted = {normalize_answer(a) for a in s.accepted_answers}
        if normalize_answer(s.solution) not in accepted:
            raise ValueError(f"station {s.id}: the solution is missing from accepted_answers")
        if "" in accepted:
            raise ValueError(f"station {s.id}: an accepted answer normalizes to an empty string")
