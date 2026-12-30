"""Original offline party rounds. Heritage fact checks: https://ich.unesco.org/en/lists
See the entries for reggae, wayang, kimjang, tango, capoeira, batik and the other
named traditions. No external question text, media or runtime requests.

Each line of ``_HERITAGE`` ends with the number of the UNESCO entry its facts were checked against
on 30 December 2026: https://ich.unesco.org/en/RL/NUMBER. Only facts are used. The wording is
written for SmoothCast, under the project's licence.
"""
import random
from itertools import zip_longest

from superquiz_older import parse

LADDER = "Puzzle Ladder"
LEVELS = ("easy", "medium", "hard")


def climb(shuffled, count):
    """Deal across available levels before repeating one, then climb in play order."""
    groups = [[q for q in shuffled if q["difficulty"] == level] for level in LEVELS]
    picked = [q for row in zip_longest(*groups) for q in row if q][:count]
    return sorted(picked, key=lambda q: LEVELS.index(q["difficulty"]))


QUESTIONS = parse("""
# Puzzle Ladder:easy
In a race you pass the runner in second place. Nobody is lapping anyone. What place are you in now?|Second|First|Third|Fourth|You take the place of the runner you passed. The leader is still ahead.
Read the word POTS backwards. What instruction appears?|STOP|POST|SPOT|TOPS|Start at S and work back through T, O and P.
A cat sits between two dogs. Each dog sees one cat. How many cats are in this scene if they see the same one?|1|2|3|4|Two sightings can be of one cat.
Take the first letter of each word in Big Owls Always Travel. What do you get?|BOAT|BOOT|BOLT|BEAT|Big gives B, Owls O, Always A and Travel T.
A sock drawer holds only red and blue socks. In the dark, how many must you take to guarantee two of one colour?|3|2|4|5|If the first two differ, the third matches either one.
Start facing north. Turn right a quarter turn twice. Which way are you facing?|South|East|West|North|You face east after the first turn and south after the second.
What comes immediately after the second A in BANANA?|N|A|B|Nothing|The second A is letter four. Letter five is N.
What word goes before both BOW and COAT to make two familiar words connected with showers?|Rain|Sun|Snow|Wind|A rainbow may appear after a shower. A raincoat keeps you dry.
# Puzzle Ladder:medium
What one word can follow tooth, hair and paint to make three tools?|Brush|Comb|Paste|Pick|A toothbrush, hairbrush and paintbrush all have bristles.
On a clock face, swap the hands of a clock showing exactly six. Which number does the long hand now point to?|6|12|3|9|At six the short hand points to 6. The long hand takes its place.
Put the English words ONE, TWO, THREE and FOUR in alphabetical order. Which comes third?|THREE|ONE|TWO|FOUR|FOUR, ONE, THREE, TWO. H comes before W.
From first strike to last, a bell strikes four times in six seconds at equal intervals. How many seconds from the first to the seventh strike?|12|14|10|9|Four strikes span three gaps of two seconds. Seven strikes span six gaps.
Yesterday was two days before Friday. What day is tomorrow?|Friday|Thursday|Saturday|Wednesday|Yesterday was Wednesday, so today is Thursday.
Cross out every letter that appears more than once in BALLOON. What remains in order?|BAN|BALON|BN|BAON|Both Ls and both Os disappear.
Four friends each shake hands once with every other friend. How many handshakes take place?|6|4|8|12|The first makes three new pairs, the next two and the next one.
Seven people stand behind me in a queue. I am fourth from the front. How many people are queuing?|11|10|12|9|Three ahead, me, then seven behind makes eleven.
# Puzzle Ladder:hard
Three boxes contain apples only, pears only and a mixture, in unknown order. Their labels say Apples, Pears and Mixed. Every label is wrong. You draw an apple from Mixed. What is in the box labelled Pears?|Both fruits|Only apples|Only pears|Neither fruit|Mixed must be all apples. Pears cannot be pears, so it must be mixed.
A photo shows my mother's only daughter's only brother. I am her only daughter. Who is in the photo?|My brother|My father|My son|My uncle|The only daughter is me. Her only brother is my brother.
How many times does the digit 1 appear on tickets numbered 1 to 21 inclusive?|13|12|11|14|Ten tens digits from 10 to 19, plus the units in 1, 11 and 21.
A ribbon is cut in half. Stack the halves exactly and cut both in half. Stack all pieces and repeat once. How many pieces now?|8|6|4|7|Each cut doubles the number of pieces, giving 2, 4, then 8.
One of three cups hides a coin. A says ‘Here’, B says ‘Not here’, C says ‘Not in A’. Exactly one sign is true. Which cup hides it?|B|A|C|None|A and C contradict each other, so one is true. B must be false, putting the coin in B.
Two days after the day before yesterday was Sunday. What day is three days before tomorrow?|Friday|Saturday|Thursday|Monday|The first clue makes today Sunday. Count back three days from Monday.
Move the first letter of each word to its end, then reverse the word order. What does CAT DOG become?|OGD ATC|ATC OGD|GDO TCA|GOD TAC|CAT becomes ATC and DOG becomes OGD. Swap their places last.
A cube is painted on all six faces and cut into 27 identical little cubes. How many little cubes have exactly two painted faces?|12|8|6|18|Only the middle cube on each of the twelve edges has exactly two painted faces.
# World Traditions:easy
A Kingston sound system is playing a style closely associated with Bob Marley. Which Jamaican genre is it?|Reggae|Fado|Flamenco|Tango|Reggae grew in Jamaica in the late 1960s.
A dancer stamps a rhythm while a guitarist plays and others clap palmas. Which Andalusian tradition is this?|Flamenco|Ballet|Hula|Tango|In flamenco, clapping can carry the rhythm alongside guitar, singing and footwork.
In a Brazilian roda, two players dodge kicks to the sound of a berimbau. What are they playing?|Capoeira|Judo|Polo|Kabaddi|Capoeira combines music and martial movements inside a circle of participants.
A bandoneon plays as couples dance in a Buenos Aires milonga. What dance is the evening built around?|Tango|Waltz|Samba|Foxtrot|Tango developed on both sides of the River Plate, in Argentina and Uruguay.
# World Traditions:medium
At a Korean kimjang gathering, what are neighbours preparing together for winter?|Kimchi|Mochi|Miso|Tempeh|Kimjang is the communal preparation and sharing of preserved vegetables.
In Indonesian batik, what is applied to keep dye off parts of the cloth?|Wax|Salt|Ink|Chalk|Wax protects selected areas and can be removed between dye baths.
An evening of fado in Lisbon usually features a singer and which pear-shaped instrument with paired strings?|Portuguese guitar|Banjo|Cello|Harp|The Portuguese guitar has six pairs of strings and often answers the singer.
In a Mexican mariachi group, which large rounded instrument provides the plucked bass line?|Guitarrón|Violin|Trumpet|Flute|The guitarrón is a deep-bodied acoustic bass instrument.
# World Traditions:hard
An Indonesian dalang brings characters to life behind a lit screen. What is this puppet tradition called?|Wayang kulit|Kabuki|Kathakali|Noh|The dalang manipulates flat leather puppets to cast shadows.
A Japanese actor freezes in a dramatic pose called a mie. Which theatre form are you watching?|Kabuki|Bunraku|Noh|Kyogen|The mie holds a moment of intense emotion still for the audience.
In a West African ensemble, a musician plays a kora. Which part is traditionally made from a large calabash?|Resonator|Strings|Bridge|Tuning rings|A hollowed half-gourd covered with hide forms the resonating body.
What do Belgian shrimp fishers traditionally ride into the sea at Oostduinkerke to pull their nets?|Horses|Camels|Oxen|Donkeys|Powerful draught horses tow nets through the shallow coastal water.
""")

_HERITAGE = """
# World Traditions:easy
Families in Mexico set out flower petals, candles and favourite dishes to welcome back departed relatives. Which festivity is this?|Day of the Dead|Cinco de Mayo|Las Posadas|Carnival|It falls at the end of October and the start of November.|00054
What do people in a Finnish sauna throw onto the hot stones to fill the room with steam?|Water|Salt|Sand|Oil|Water cast on the heated stones is at the heart of the experience.|01596
Players strike a small ball called a sliotar with a flat-ended wooden stick. Which Irish field game is this?|Hurling|Gaelic football|Rounders|Road bowling|The stick is a hurley. The version played by women is called camogie.|01263
A Paris baker makes shallow cuts in a long crusty loaf of flour, water, salt and yeast. Which bread is it?|Baguette|Brioche|Focaccia|Croissant|The cuts are known as the baker's signature.|01883
In which country is water poured and splashed at Songkran, the new year celebrated in April?|Thailand|Japan|India|Nepal|The water stands for cleansing, reverence and good fortune.|01719
A singer in the Alps switches between chest voice and head voice on syllables that mean nothing. What is the technique called?|Yodelling|Plainsong|Humming|Beatboxing|Some yodels have no words at all. Others add a yodelled chorus to verses.|02287
What is the art of training birds of prey to fly and hunt with people called?|Falconry|Taxidermy|Archery|Beekeeping|It has been practised for more than 4,000 years, at first as a way to obtain food.|01708
Gongs, xylophones and drums play interlocking parts in a gamelan. Which country is this orchestra from?|Indonesia|Mongolia|Peru|Morocco|Carvings at the eighth-century temple of Borobudur show the practice.|01607
# World Traditions:medium
Teams in Catalonia raise castells in front of the town hall. What are castells made of?|People|Snow|Wine barrels|Straw bales|Castellers stand on one another's shoulders, six to ten levels high.|00364
How do people send messages in Silbo Gomero, a language of the Canary Islands?|By whistling|By drumming|By hand signs|By clapping|It turns Spanish vowels and consonants into whistles of different pitch.|00172
Which cloth from Ghana is made of woven strips, with finished designs named after proverbs and sayings?|Kente|Tartan|Batik|Damask|Colour and design can reflect the age and social status of the wearer.|02130
A carved animal head tops the morin khuur, the two-stringed fiddle of Mongolia. Which animal is it?|Horse|Camel|Wolf|Eagle|The strings and the bow are made of horsehair too.|00068
Pairs of dancers march in a long procession, following the figures set by the first pair. Which Polish dance is this?|Polonaise|Flamenco|Tarantella|Tango|It is a fixture at the balls held for Polish high school students.|01982
A decorator of Ukrainian pysanka eggs draws the pattern before each dip in the dye. What is it drawn with?|Wax|Chalk|Flour paste|Pencil|The dye colours everything except the waxed areas.|02134
Which dance of Gujarat circles a lamp in a clay pot during the festival of Navaratri?|Garba|Bhangra|Kathak|Bharatanatyam|The dancers sing and clap as the slow circle builds to a whirl.|01962
Korean families make sauces called jang from soybeans. Which process turns the beans into sauce?|Fermentation|Distillation|Smoking|Freezing|Soy sauce, soybean paste and red chilli paste are all kinds of jang.|01975
# World Traditions:hard
In which city was the Mevlevi order, known for its whirling dances, founded in 1273?|Konya|Istanbul|Bursa|Ankara|The order spread from Konya through the Ottoman Empire.|00100
At a Mevlevi sema, which kind of instrument does the musician called the neyzen play?|Flute|Drum|Cymbals|Lute|The singer and flute player are joined by a kettledrummer and a cymbal player.|00100
Which Hungarian couple dance is improvised within set rules, often to a string band?|Csárdás|Polonaise|Mazurka|Ländler|Each region of Hungary has its own gestures and figures.|01892
What is the procession of horsemen led by the Emir of Kano in Nigeria to mark the Eid festivals called?|Durbar|Corroboree|Fantasia|Palio|Gun salutes at the palace gates open and close each procession.|01895
In eastern Angola, people trace figures called sona around marked points. What do they draw them in?|Sand|Snow|Wet plaster|Ash|The figures pass on stories, and schools now use them to teach mathematics.|01994
Which wind instrument sets the rhythm while a Catalan castell is being built?|Gralla|Bagpipes|Panpipes|Ocarina|Musicians play before, during and after the climb.|00364
Which Finnish word names the steam that rises from the hot stones of a sauna?|Löyly|Sisu|Pulla|Talkoot|The word can mean spirit as well as steam.|01596
What do teams in Santiago Sacatepéquez, Guatemala, make from tissue paper to connect with their ancestors around the Day of the Dead?|Giant kites|Paper boats|Lanterns|Masks|The making takes several months. The finished work is shown at the fair or flown.|01991
"""
QUESTIONS += parse(_HERITAGE)


def extra(count, difficulty=None, rng=None):
    """Fresh short-answer-safe ladder puzzles when the authored pool runs out."""
    if difficulty and difficulty not in LEVELS:
        return
    rng = rng or random.SystemRandom()
    names = "Ada Ben Cleo Dev Ema Finn Gia Hugo Iris Jay Kai Liv Max Nia Oli Pia".split()
    for index in range(count):
        level = difficulty or LEVELS[index % len(LEVELS)]
        order = rng.sample(names, 4)
        a, b, c, d = order
        target = rng.randrange(4)
        if level == "easy":
            place = ("first", "second", "third", "fourth")[target]
            prompt = f"{a}, {b}, {c}, {d} queue in that order, front first. {d} moves to the front. Who is {place}?"
            answer = (d, a, b, c)[target]
            why = f"The new queue is {d}, {a}, {b}, {c}."
        elif level == "medium":
            prompt = (f"{a}, {b}, {c}, {d} sit clockwise around a table. "
                      f"{a} swaps seats with {b}. Who now sits opposite {order[target]}?")
            answer = (d, c, b, a)[target]
            why = f"Clockwise from the original first seat the order is {b}, {a}, {c}, {d}."
        else:
            item = rng.choice(("map", "key"))
            prompt = (f"{a} has the key and {b} has the map. {c} and {d} hold nothing. "
                      f"{a} swaps belongings with {c}, then {c} with {b}, then {c} with {d}. Who has the {item}?")
            answer = d if item == "map" else b
            why = f"The map moves from {b} to {c} to {d}. The key ends with {b}."
        yield {"question": prompt, "answer": answer, "incorrect_answers": [n for n in order if n != answer],
               "explanation": why, "category": LADDER, "difficulty": level}
