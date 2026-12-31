"""Offline, reproducible rounds. The prompt alone should suffice for typed play."""
from itertools import combinations, product
import random

LEVELS = ("easy", "medium", "hard")
EVENTS = {
    1066: "Battle of Hastings", 1215: "Magna Carta sealed", 1453: "Fall of Constantinople",
    1492: "Columbus reaches the Caribbean", 1666: "Great Fire of London",
    1776: "US Declaration of Independence", 1789: "Storming of the Bastille",
    1815: "Battle of Waterloo", 1837: "Victoria becomes queen", 1851: "Great Exhibition opens",
    1859: "On the Origin of Species published", 1869: "Suez Canal opens",
    1889: "Eiffel Tower opens", 1896: "First modern Olympics", 1903: "Wright Flyer takes off",
    1912: "Titanic sinks", 1914: "First World War begins", 1922: "Tutankhamun’s tomb found",
    1928: "Fleming discovers penicillin", 1930: "First FIFA World Cup",
    1939: "Second World War begins in Europe", 1945: "United Nations founded",
    1947: "India gains independence", 1948: "UK NHS launches", 1953: "First confirmed Everest ascent",
    1957: "Sputnik 1 launches", 1961: "Gagarin orbits Earth", 1969: "Apollo 11 Moon landing",
    1977: "Star Wars opens in US cinemas", 1981: "First space shuttle flight",
    1986: "Chernobyl disaster", 1989: "Berlin Wall falls", 1990: "Germany reunified",
    1994: "Channel Tunnel opens", 1997: "Hong Kong handover", 2000: "Sydney Olympics",
    2001: "Wikipedia launches", 2002: "Euro notes enter circulation", 2005: "YouTube launches",
    2007: "First iPhone released", 2012: "London hosts its third Olympics",
    2016: "Rio Olympics", 2019: "First black hole image published", 2021: "Perseverance lands on Mars",
}

# Six distinct examples per link. Neighbouring links supply same-domain distractors.
GROUPS = (
    (
        ("Fruit", "mango peach plum pear cherry kiwi"),
        ("Herbs", "basil mint thyme dill sage parsley"),
        ("Cheeses", "brie cheddar gouda stilton feta mozzarella"),
        ("Pasta shapes", "penne fusilli rigatoni farfalle macaroni linguine"),
        ("Ball sports", "tennis cricket football baseball squash basketball"),
        ("Board games", "chess draughts backgammon ludo go snakes-and-ladders"),
        ("Dance styles", "tango waltz foxtrot salsa rumba quickstep"),
        ("String instruments", "cello violin viola harp banjo mandolin"),
        ("Dog breeds", "beagle poodle dachshund greyhound whippet corgi"),
        ("Birds", "magpie robin finch swallow wren heron"),
    ),
    (
        ("Italian cities", "Naples Turin Milan Florence Genoa Palermo"),
        ("Spanish cities", "Seville Málaga Bilbao Valencia Granada Zaragoza"),
        ("Japanese cities", "Kyoto Osaka Yokohama Kobe Sapporo Nagoya"),
        ("Australian cities", "Perth Brisbane Adelaide Hobart Darwin Melbourne"),
        ("Brazilian cities", "Salvador Recife Manaus Curitiba Fortaleza Brasília"),
        ("African capitals", "Nairobi Accra Dakar Kigali Lusaka Kampala"),
        ("European rivers", "Danube Seine Thames Rhine Elbe Vistula"),
        ("Caribbean islands", "Barbados Jamaica Cuba Aruba Grenada Dominica"),
        ("Mountain ranges", "Andes Alps Himalayas Rockies Pyrenees Carpathians"),
        ("US states", "Nevada Oregon Utah Maine Vermont Idaho"),
    ),
    (
        ("Greek letters", "theta sigma omega epsilon lambda kappa"),
        ("Moons of Uranus", "Miranda Titania Ariel Umbriel Oberon Puck"),
        ("Constellations", "Cygnus Lyra Aquila Perseus Draco Andromeda"),
        ("Noble gases", "argon xenon krypton neon helium radon"),
        ("Cloud genera", "cirrus stratus cumulus altostratus cirrocumulus nimbostratus"),
        ("Greek muses", "Calliope Clio Erato Euterpe Melpomene Terpsichore"),
        ("Roman emperors", "Hadrian Trajan Nero Claudius Domitian Vespasian"),
        ("Poetic forms", "villanelle sonnet sestina limerick haiku triolet"),
        ("Tempo markings", "adagio presto largo andante allegro vivace"),
        ("Art movements", "Cubism Surrealism Futurism Impressionism Dada Expressionism"),
    ),
)


def card(topic, level, title, parts, answer, wrong, why):
    return dict(category=topic, difficulty=level, question=" · ".join([title, *parts]),
                answer=answer, incorrect_answers=wrong, explanation=why)


def ask_for_number(question):
    """Typed Link Three: "bird" or "clouds" is as good as our own name for the group."""
    choices = [question["answer"], *question["incorrect_answers"]]
    random.SystemRandom().shuffle(choices)
    title, *clues = question["question"].split(" · ")
    labels = " / ".join(f"{i}. {name}" for i, name in enumerate(choices, 1))
    number = str(choices.index(question["answer"]) + 1)
    # The list goes in the title: quizClue draws every later part as a clue tile.
    question.update(question=" · ".join([f"{title} Type the number: {labels}", *clues]), answer=number,
                    explanation=f"{number}. {question.get('explanation', '')}")


def rounds():
    rng = random.Random(10405)
    years = sorted(EVENTS)
    seen = set()
    for rank, level in enumerate(LEVELS):
        # Sort candidate sets by their closest two dates at the tested end.
        for turn in range(120):
            first = turn % 2 == 0
            for _ in range(5000):
                dates = tuple(sorted(rng.sample(years, 4)))
                gap = dates[1] - dates[0] if first else dates[3] - dates[2]
                if dates not in seen and (0 if gap >= 60 else 1 if gap >= 10 else 2) == rank:
                    break
            else:
                raise ValueError("Insufficient distinct timelines")
            seen.add(dates)
            answer = EVENTS[dates[0 if first else -1]]
            parts = rng.sample([EVENTS[y] for y in dates], 4)
            yield card("Time Shuffle", level, "Which happened first?" if first else "Which happened last?",
                       parts, answer, [s for s in parts if s != answer],
                       " → ".join(f"{y} {EVENTS[y]}" for y in dates))

        group = GROUPS[rank]
        for answer, examples in group:
            # Pair complementary triples so every example appears equally often.
            triples = list(combinations(examples.split(), 3))
            for pos in rng.sample(range(10), 6):
                for trio in (triples[pos], triples[-1-pos]):
                    wrong = rng.sample([name for name, _ in group if name != answer], 3)
                    more = [s for s in examples.split() if s not in trio]
                    yield card("Link Three", level, "What links these three?", list(trio), answer, wrong,
                               f"{answer}. Three more examples are " + ", ".join(more) + ".")

        points = ["North", "East", "South", "West"]
        turns = {"Left": -1, "Right": 1, "About-face": 2}
        paths = [(start, moves) for start in range(4)
                 for moves in product(turns, repeat=rank + 4)]
        for start, moves in rng.sample(paths, 120):
            route = [points[start]]
            for move in moves:
                start = (start + turns[move]) % 4
                route.append(points[start])
            yield card("Turn Tracker", level, "Which way do you finish facing?", ["Face " + route[0], *moves],
                       route[-1], [p for p in points if p != route[-1]],
                       "Left and right are quarter turns. An about-face is half a turn. " + " → ".join(route))


QUESTIONS = list(rounds())
