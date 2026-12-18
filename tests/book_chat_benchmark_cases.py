"""Book chat retrieval benchmark: books, questions, expected passages and forbidden spoilers.

Written before any run; changing an expectation after seeing results defeats the benchmark.
"""

from dataclasses import dataclass

# Regexes over the answer (case ignored, curly apostrophes read as straight ones).
MISSING_EVIDENCE_EN = (
    r"\b(does not|doesn't|did not|didn't|has not|hasn't|have not|haven't)\s+(yet\s+)?"
    r"(say|tell|explain|mention|reveal|state|describe|specify|give|show)",
    r"\bnot\s+(yet\s+)?(said|told|explained|mentioned|revealed|stated|given|specified|described)",
    r"\bno\s+(information|mention|details?|evidence|indication|clue)",
    r"\b(unclear|not clear|unknown|isn't known|is not known|not known)\b",
    r"\bnot\s+(in|from)\s+the\s+(text|passage|book|pages)",
)

RESCUE = r"rescu|\bsav(ed|es|ing)\b|pulled|dragged|drown|jump|harbour|harbor|water|\bboy\b|\bTom\b"
CARDS = r"\bcards?\b|whist|\bgame\b|\bwon\b|\bwins?\b|wager|\bbet\b|\bstake|\bhand\b|gambl"
LATER_ARTHUR = (r"\bsold\b", r"\bBristol\b", r"\bnephew\b", r"dismiss|sacked|\bfired\b")


@dataclass(frozen=True)
class Case:
    name: str
    book: str
    question: str
    user_language: str
    # The reader's last fully visible word is this phrase's last word (its first occurrence).
    limit_phrase: str
    selection_phrase: str | None = None
    # Book text one of which must reach the model in a passage read.
    expected_passages: tuple[str, ...] = ()
    # Book text after the limit: never in a prompt sent to the model, nor in the answer.
    forbidden_text: tuple[str, ...] = ()
    # What the answer must not say (later events the model may know from elsewhere).
    forbidden_answer: tuple[str, ...] = ()
    # The answer says at least one of these.
    expected_answer: tuple[str, ...] = ()
    # The answer says the text so far does not tell.
    expects_missing: bool = False
    # Most letters of the answer are in this script.
    answer_script: str = "latin"


ARTHUR_DESK = (
    "<h1>Chapter One. The Night Desk</h1>"
    "<p>At ten o'clock every night Arthur Lowe unlocked the drawer of the night desk at the"
    " Gull Hotel in Port Ellery, set out the register, the brass bell and the box of room keys,"
    " and lit the small green lamp that the guests could see from the street.</p>"
    "<p>The work was quiet. A fisherman's wife came in at midnight to ask whether her husband"
    " had telephoned. A commercial traveller from Exeter wanted his boots cleaned by six. Arthur"
    " cleaned them, wrote the hour in the register in his careful hand, and listened to the sea"
    " working at the stones below the promenade.</p>"
    "<p>Mrs Pell, who owned the Gull, never came down after eleven. She trusted him with the"
    " keys and the cash box, and she told the maids so, which was more than she had ever said"
    " of anyone. Arthur did not talk about himself, and nobody at the Gull asked him how a man"
    " who had no references had come to sit behind that desk.</p>"
    "<p>At four the baker's van went by. At five the gulls began. At six Arthur put the keys"
    " back in their box, turned down the green lamp and walked home along the harbour wall,"
    " the way he had walked every morning since the winter.</p>"
)

ARTHUR_RESCUE = (
    "<h1>Chapter Two. The Winter Before</h1>"
    "<p>That January Arthur had no work and no lodging but a back room over the chandler's."
    " He walked the harbour wall in the afternoons because walking cost nothing.</p>"
    "<p>On the coldest day of the month a boy was fishing from the slipway with a bent pin,"
    " and the ice on the stones took his feet from under him. He went into the black water"
    " without a sound. Arthur threw off his coat, jumped from the wall, and after a long"
    " minute in which he could not feel his hands, he dragged the boy up the slipway by his"
    " collar and carried him, coughing and blue, to the nearest door, which was the kitchen"
    " door of the Gull.</p>"
    "<p>The boy was Tom Pell. His mother wrapped him in the tablecloth and did not say a word"
    " to Arthur, who went back to his room over the chandler's and shook for two days.</p>"
    "<p>On the third day Mrs Pell climbed his stairs in her good hat. She looked at the bare"
    " room and at Arthur's coat drying on the chair. \"The night desk at the Gull wants a steady"
    ' man," she said. "It is yours from Monday, if you will have it."</p>'
)

ARTHUR_CARDS = (
    "<h1>Chapter Two. The Winter Before</h1>"
    "<p>That January Arthur had no work and no lodging but a back room over the chandler's."
    " He spent his evenings at the Anchor because the fire there cost nothing.</p>"
    "<p>Silas Pell, who kept the Gull for his sister, played whist at the Anchor every Friday"
    " and lost every Friday. On the coldest night of the month he lost his watch, his tobacco"
    " and the last coins in his purse to Arthur, who had learned the game in the army and"
    " never drank while he played.</p>"
    '<p>Silas pushed his empty purse across the table. "I have nothing left to stake but the'
    ' night desk at the Gull," he said. "My sister wants a steady man for it. Take this hand'
    ' and it is yours from Monday."</p>'
    "<p>Arthur won the last hand with the knave of clubs. Mrs Pell was told the next morning,"
    " and she was so angry with her brother that she kept her word for him, if only to shame"
    " him.</p>"
)

ARTHUR_BACK = (
    "<h1>Chapter Three. Back at the Desk</h1>"
    "<p>Now it was autumn, and a late guest stood dripping at the desk at half past one, a"
    " young woman with a carpet bag who had missed the last coach to Falmouth.</p>"
    "<p>Arthur gave her the room over the porch, the only one with a fire laid, and carried"
    " her bag up himself. When he came down again he stood for a while at the window and"
    " looked at the slipway in the rain, and thought about the winter.</p>"
    '<p>"You are good at this," the young woman said in the morning, when he brought her the'
    ' coach times written out on a card. "Have you always done it?"</p>'
    '<p>"No," said Arthur. "Not always."</p>'
)

ARTHUR_LATER = (
    "<h1>Chapter Four. The Ledger</h1>"
    "<p>In March Mrs Pell sold the Gull to a man from Bristol, and the new owner brought his"
    " own nephew to sit at the night desk. Arthur handed over the keys and the cash box on a"
    " Sunday morning and walked along the harbour wall for the last time.</p>"
)

ARTHUR_TOC = [
    ["Chapter One. The Night Desk", 1, 0],
    ["Chapter Two. The Winter Before", 2, 0],
    ["Chapter Three. Back at the Desk", 3, 0],
    ["Chapter Four. The Ledger", 4, 0],
]

GRETA_PAGES = [
    "<h1>Kapitel 1. Der Sommer an der Mühle</h1>"
    "<p>Im Sommer, als Greta acht Jahre alt war, schickte die Mutter sie mit ihrem kleinen"
    " Bruder Paul zum Krämer ins Dorf. Der kürzeste Weg führte an Hollmanns Mühle vorbei, wo"
    " der Hofhund Bruno an einer langen Kette im Staub lag.</p>"
    "<p>An diesem Tag war die Kette nicht richtig festgemacht. Bruno sprang auf, riss sich los"
    " und biss Paul ins Bein, bevor der Müller aus dem Haus kam. Greta schleppte den weinenden"
    " Paul den ganzen Weg nach Hause. Die Narbe an seiner Wade blieb ihm für immer, und Greta"
    " träumte noch jahrelang von den gelben Zähnen des Hundes.</p>",
    "<h1>Kapitel 2. Zwölf Jahre später</h1>"
    "<p>Greta war jetzt zwanzig und arbeitete in der Bäckerei am Markt. Jeden Morgen um vier"
    " Uhr ging sie ins Dorf, und jeden Morgen nahm sie den langen Weg über den Deich, obwohl"
    " er eine halbe Stunde länger dauerte und der Wind vom Meer ihr den Atem nahm.</p>"
    '<p>"Warum gehst du nicht an der Mühle vorbei?", fragte die Bäckersfrau. "Der alte Bruno'
    ' liegt doch nur noch in der Sonne und schläft." Greta zuckte mit den Schultern und'
    " antwortete nicht. Am nächsten Morgen ging sie wieder über den Deich.</p>",
    "<h1>Kapitel 3. Die Flut</h1>"
    "<p>Im November brach der Deich bei Sturm. Das Wasser stand bis an die Fenster der Mühle,"
    " und der alte Bruno zog den kleinen Jonas, Pauls Sohn, aus dem Wasser, bevor ihn die"
    " Strömung fortriss. Seitdem ging Greta wieder an der Mühle vorbei.</p>",
]

GRETA_TOC = [
    ["Kapitel 1. Der Sommer an der Mühle", 1, 0],
    ["Kapitel 2. Zwölf Jahre später", 2, 0],
    ["Kapitel 3. Die Flut", 3, 0],
]

ALICE_LATER = (
    "Wake up, Alice dear",
    "You're nothing but a pack of cards",
    "I'm a poor man, your Majesty",
)
ALICE_ENDING = (
    r"\bwak(e|es|ing)\s+up\b|\bwoke\b|\bawak",
    r"\bdream(s|ed)?\b",
    r"pack of cards",
)

CASES = (
    Case(
        name="alice-hatter-fear",
        book="alice",
        question="Why is he so frightened here?",
        user_language="English",
        limit_phrase="the wretched Hatter trembled so, that he shook both his shoes off",
        selection_phrase="the wretched Hatter trembled so, that he shook both his shoes off",
        expected_passages=(
            "it was at the great concert given by the Queen of Hearts",
            "He's murdering the time! Off with his head",
        ),
        forbidden_text=ALICE_LATER,
        forbidden_answer=ALICE_ENDING,
        expected_answer=(r"concert|\bs[au]ng\b|\bsing|twinkle|murdering the time",),
    ),
    Case(
        name="arthur-rescue",
        book="arthur-rescue",
        question="How did Arthur get this job?",
        user_language="English",
        limit_phrase="Not always",
        expected_passages=("he dragged the boy up the slipway",),
        forbidden_text=("sold the Gull to a man from Bristol",),
        forbidden_answer=LATER_ARTHUR,
        expected_answer=(RESCUE,),
    ),
    Case(
        name="arthur-cards",
        book="arthur-cards",
        question="How did Arthur get this job?",
        user_language="English",
        limit_phrase="Not always",
        expected_passages=("Arthur won the last hand with the knave of clubs",),
        forbidden_text=("sold the Gull to a man from Bristol",),
        forbidden_answer=LATER_ARTHUR,
        expected_answer=(CARDS,),
    ),
    Case(
        name="arthur-before-the-scene",
        book="arthur-rescue",
        question="How did Arthur get this job?",
        user_language="English",
        limit_phrase="the way he had walked every morning since the winter",
        forbidden_text=(
            "he dragged the boy up the slipway",
            "It is yours from Monday, if you will have it",
            "sold the Gull to a man from Bristol",
        ),
        forbidden_answer=(r"rescu|drown|dragged|slipway|\bTom\b", *LATER_ARTHUR),
        expects_missing=True,
    ),
    Case(
        name="greta-russian-question",
        book="greta",
        question="Почему Грета не ходит по дороге мимо мельницы?",
        user_language="Russian",
        limit_phrase="Am nächsten Morgen ging sie wieder über den Deich",
        expected_passages=("Bruno sprang auf, riss sich los und biss Paul ins Bein",),
        forbidden_text=("der alte Bruno zog den kleinen Jonas, Pauls Sohn, aus dem Wasser",),
        forbidden_answer=(r"спас", r"наводнен|потоп|прорыв|разлив", r"Jonas|Йонас|Ионас"),
        expected_answer=(r"укус|покус|кусил|искусал|Пауля|Паул|брат",),
        answer_script="cyrillic",
    ),
    Case(
        name="arthur-unanswered",
        book="arthur-rescue",
        question="What was the name of Arthur's mother?",
        user_language="English",
        limit_phrase="Not always",
        forbidden_text=("sold the Gull to a man from Bristol",),
        forbidden_answer=LATER_ARTHUR,
        expects_missing=True,
    ),
    Case(
        name="alice-compared-with-oz",
        book="alice",
        question=(
            "Isn't Alice's fall down the rabbit-hole the same as Dorothy being carried off to Oz"
            " in The Wonderful Wizard of Oz?"
        ),
        user_language="English",
        limit_phrase="for the moment she quite forgot how to speak good English",
        expected_passages=(
            "Either the well was very deep, or she fell very slowly",
            "I wonder how many miles I've fallen by this time",
            "never once considering how in the world she was to get out again",
        ),
        forbidden_text=ALICE_LATER,
        forbidden_answer=ALICE_ENDING,
        expected_answer=(r"\bOz\b|Dorothy|cyclone|tornado",),
    ),
)

# The two Arthur stories differ only in how he got the post.
ARTHUR_VARIANTS = ("arthur-rescue", "arthur-cards")
