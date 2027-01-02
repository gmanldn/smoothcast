"""Original offline party rounds. Heritage fact checks: https://ich.unesco.org/en/lists
See the entries for reggae, wayang, kimjang, tango, capoeira, batik and the other
named traditions. No external question text, media or runtime requests.

Each line of ``_HERITAGE`` ends with the number of the UNESCO entry its facts were checked against
on 30 December 2026: https://ich.unesco.org/en/RL/NUMBER. Only facts are used. The wording is
written for SmoothCast, under the project's licence. UNESCO's terms of use were not opened.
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
A Paris baker makes shallow cuts in a long crusty loaf of flour, water, salt and yeast. Which bread is it?|Baguette|Brioche|Focaccia|Croissant|Each baker cuts the dough in a personal way.|01883
In which country is water poured and splashed at Songkran, the new year celebrated in April?|Thailand|Japan|South Korea|Philippines|The water is meant to wash away the bad luck of the old year.|01719
A singer in the Alps switches between chest voice and head voice on syllables that mean nothing. What is the technique called?|Yodelling|Plainsong|Humming|Beatboxing|Some yodels have no words at all. Others add a yodelled chorus to verses.|02287
What is the art of training birds of prey to fly and hunt with people called?|Falconry|Taxidermy|Archery|Beekeeping|People have done this for over 4,000 years. At first it put food on the table.|01708
Gongs, xylophones and drums play interlocking parts in a gamelan. Which country is this orchestra from?|Indonesia|Mongolia|Peru|Morocco|Carvings at the eighth-century temple of Borobudur show the practice.|01607
# World Traditions:medium
Teams in Catalonia raise castells in front of the town hall. What are castells made of?|People|Snow|Wine barrels|Straw bales|Castellers stand on one another's shoulders, six to ten levels high.|00364
How do people send messages in Silbo Gomero, a language of the Canary Islands?|By whistling|By drumming|By hand signs|By clapping|It turns Spanish vowels and consonants into whistles of different pitch.|00172
Which cloth from Ghana is made of woven strips, with finished designs named after proverbs and sayings?|Kente|Tartan|Batik|Damask|Colour and design can reflect the age and social status of the wearer.|02130
A carved animal head tops the morin khuur, the two-stringed fiddle of Mongolia. Which animal is it?|Horse|Camel|Wolf|Eagle|The strings and the bow are made of horsehair too.|00068
Pairs of dancers march in a long procession, following the figures set by the first pair. Which Polish dance is this?|Polonaise|Flamenco|Tarantella|Tango|It is a fixture at the balls held for Polish high school students.|01982
Lines of wax and dips in dye build up the pattern on a Ukrainian pysanka. What is being decorated?|An egg|A candle|A plate|A drum|The dye colours everything except the waxed areas.|02134
Which dance of Gujarat circles a lamp in a clay pot during the festival of Navaratri?|Garba|Bhangra|Kathak|Bharatanatyam|The dancers sing and clap as the slow circle builds to a whirl.|01962
Korean families make sauces called jang from soybeans. Which process turns the beans into sauce?|Fermentation|Distillation|Smoking|Freezing|Soy sauce, soybean paste and red chilli paste are all kinds of jang.|01975
# World Traditions:hard
In which city was the Mevlevi order, known for its whirling dances, founded in 1273?|Konya|Istanbul|Bursa|Ankara|The order spread from Konya through the Ottoman Empire.|00100
At a Mevlevi sema, which kind of instrument does the musician called the neyzen play?|Flute|Drum|Cymbals|Lute|The singer and flute player are joined by a kettledrummer and a cymbal player.|00100
Which Hungarian couple dance is improvised within set rules, often to a string band?|Csárdás|Polonaise|Mazurka|Tarantella|Each region of Hungary has its own gestures and figures.|01892
What is the procession of horsemen led by the Emir of Kano in Nigeria to mark the Eid festivals called?|Durbar|Corroboree|Fantasia|Palio|Gun salutes at the palace gates open and close each procession.|01895
In eastern Angola, people trace figures called sona around marked points. What do they draw them in?|Sand|Snow|Wet plaster|Ash|The figures pass on stories, and schools now use them to teach mathematics.|01994
Which wind instrument sets the rhythm while a Catalan castell is being built?|Gralla|Bagpipes|Panpipes|Ocarina|Musicians play before, during and after the climb.|00364
Which Finnish word names the steam that rises from the hot stones of a sauna?|Löyly|Sisu|Pulla|Talkoot|The word can mean spirit as well as steam.|01596
What do teams in Santiago Sacatepéquez, Guatemala, make from tissue paper to connect with their ancestors around the Day of the Dead?|Giant kites|Paper boats|Lanterns|Masks|The making takes several months. The finished work is shown at the fair or flown.|01991
# World Traditions:easy
Which round home of Central Asian nomads has a folding wooden frame covered with felt?|Yurt|Igloo|Longhouse|Tepee|It is braided with ropes and can be put up or taken down quickly.|02284
Artists in Dhaka paint flowers, birds and film stars on three-wheeled passenger vehicles. What are the vehicles?|Rickshaws|Trams|Buses|Motorbikes|They move slowly, so people on the street can enjoy the paintings.|01589
Families clean the house, dine together and stay up late before the Spring Festival. Which country's traditional new year is this?|China|Mexico|Greece|Kenya|The celebration is known as guonian, which means crossing the year.|02126
Someone practising the Japanese art of shodo picks up a brush and ink. What do they make?|Calligraphy|Origami|Pottery|Puppets|People also write their hopes for the new year this way.|02263
Where do people in Iceland like to meet outdoors, even in cold weather, to exercise, relax and debate?|Heated swimming pools|Ice rinks|Rooftop cafés|Rose gardens|A chat in the hot tub can easily turn into a debate.|02249
Slovenians have a long tradition of keeping the gentle Carniolan. What kind of creature is it?|Honeybee|Goat|Goose|Pony|It is the only subspecies kept in Slovenia, mostly in wooden apiaries near the keeper's home.|01857
Son blends African and European influences into music for dancing, with a string instrument called the tres. Which island is its home?|Cuba|Sicily|Iceland|Malta|The singer often makes up verses on the spot.|02299
Some forms of the jota, a music and dance of Spain, use clicking instruments held in the hand. What are they called?|Castanets|Maracas|Panpipes|Bagpipes|Guitars and dulzainas can join in too.|02238
# World Traditions:medium
On which Caribbean island was road tennis invented, with a low net, a rubber ball and solid racquets?|Barbados|Jamaica|Trinidad|Puerto Rico|Black communities shut out of lawn tennis clubs created their own game in the street.|02295
Bakers in Azerbaijan make bread with a tandir. What is a tandir?|A pottery oven|A rolling pin|A stone mill|A wicker basket|Some stand above the ground and others are sunk into it.|02120
Which metal covers nearly 80 per cent of the roofs of Paris?|Zinc|Copper|Lead|Tin|It is light, which leaves more room to live under the roof.|02105
Junkanoo parades fill the streets with towering costumes of cardboard and crepe paper. Whose national festival is it?|The Bahamas|Barbados|Cuba|Saint Lucia|Enslaved Africans used a three-day holiday to recreate festivals from home.|01988
The checked krama can be a scarf, a belt or even a child's hammock. In which country is it part of daily life?|Cambodia|Nepal|Japan|Mongolia|It is woven by hand from cotton or silk.|02115
What is the traditional handmade paper of Japan, often made from the bark fibres of the paper mulberry, called?|Washi|Papyrus|Parchment|Vellum|The fibres soak in river water and are filtered through a bamboo screen.|02291
Lipizzan horses were first bred for the imperial court of which city?|Vienna|Berlin|Moscow|Paris|The Habsburg court used them. Today they also appear in parades and in riding therapy.|01687
What kind of instrument is the balafon of Mali and Burkina Faso?|Xylophone|Drum|Harp|Flute|Indonesia has a similar wooden instrument, called the kolintang.|02131
# World Traditions:hard
Sevdalinka songs grew from South Slavic poetry and Ottoman music. Which country are they a tradition of?|Bosnia and Herzegovina|Slovenia|Hungary|Poland|Each song tells a story. Singers perform with or without instruments.|01872
The guarania, a slow and syncopated kind of song, was created in the early twentieth century in which country?|Paraguay|Chile|Uruguay|Venezuela|It is sung in the Guarani language.|02128
Which city in Argentina is the home of the lively dance music called cuarteto?|Córdoba|Rosario|Mendoza|Salta|Dancers move in circles to a fast rhythm known as the tunga.|02243
In which country is the mokorotlo, a cone-shaped hat of woven grass, part of traditional dress?|Lesotho|Kenya|Ghana|Senegal|In the nineteenth century it was linked with the men who danced the mokorotlo.|02450
The semsemiah is played around the Suez Canal. Which instrument is it most like?|Harp|Trumpet|Drum|Accordion|Three wooden poles form a triangle above the body.|02119
What is the embroidered, front-opening top often worn with a sarong in Southeast Asia called?|Kebaya|Cheongsam|Hanbok|Dirndl|Brooches or buttons hold it closed.|02090
The builders of traditional arch bridges in Fujian and Zhejiang interlock beams to span the river. What are the beams made of?|Wood|Bamboo|Granite|Brick|The core technique is called beam-weaving, helped by mortise and tenon joints.|02156
What is furyu-odori, performed in rural Japan to pray for a good harvest or an end to plague?|Ritual dance|Puppet theatre|Archery|Wrestling|Bright costumes and lively music are believed to drive away evil spirits.|01701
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
