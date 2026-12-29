"""Original offline wordplay. Keep the same clues solvable without seeing options."""

LINKS = "Missing Links"
DOUBLE = "Double Meanings"
LEVELS = ("easy", "medium", "hard")

# left + answer, answer + right. Decoys match the answer length.
_BRIDGES = (
    """
snow ball room bell book back
sun flower pot garden summer butter
rain bow string hat cap pin
foot print out brush stool light
pop corn field seed cake crop
cup board walk plate stand glass
sea horse shoe shell water beach
door bell hop knob step ring
bed room mate side time post
tooth brush stroke paste floss fairy
book case load mark worm sale
sun burn out beam spot dial
""",
    """
star dust bin fish ship rock
butter fly trap cup nut bee
light house boat shade tower board
news paper clip stand print sheet
jelly fish bone bean cake roll
air port hole mail line ship
hair pin ball cut net tie
black bird cage jack belt bush
wall paper back clock board stone
wood work shop land wind shed
tea spoon bill towel plate glass
fire place mat brand house light
""",
    """
ear ring tone drum lobe ache
honey moon light comb cake pots
over time table coat head load
back ground work street garden pocket
green house hold field light water
life guard rail saver watch board
under stand still cover world shirt
cross word play road walk fire
head light house stone board dress
water proof read wheel front field
key stone wall board chain house
hand shake down stand print brake
""",
)

# Two senses, a shared answer and three near misses.
_SENSES = (
    """
A flying mammal|A cricketer swings it|bat|owl|net|rod
The sound of a dog|The outer layer of a tree|bark|yelp|wood|skin
A place to keep savings|The edge of a river|bank|safe|edge|cash
A finger ornament|The sound of a telephone|ring|band|bell|tone
A place to play on swings|To leave a car in a space|park|yard|stop|play
A citrus fruit|A colour between red and yellow|orange|pomelo|yellow|citrus
A season after winter|A coil that bounces back|spring|summer|spiral|autumn
A surface for projecting a film|To check passengers for danger|screen|cinema|search|filter
A duck's mouthpart|A request for payment|bill|beak|debt|cash
A bright point in the night sky|The lead performer in a film|star|moon|hero|cast
An elephant's long nose|The main stem of a tree|trunk|bough|roots|snout
A postage label on a letter|To bring your foot down hard|stamp|label|stomp|press
""",
    """
A contest between two teams|A thin stick used to start a fire|match|sport|spark|round
A person who officiates in court|To assess entries in a competition|judge|clerk|score|weigh
A bird with long legs and a long neck|A machine lifting steel beams|crane|heron|hoist|stork
A group of fish|A place with pupils and teachers|school|stream|lesson|shoals
A paper container for a letter|The outer skin of a hot-air balloon|envelope|covering|wrapping|postcard
A musical sound of a particular pitch|A short written reminder|note|tone|memo|beat
An animal's foot with claws|To scrape at something like a dog|paw|pad|leg|dig
A flat fish|The underside of a shoe|sole|bass|heel|carp
A flat dish for food|To coat a metal with a thin layer of gold|plate|cover|glaze|china
A person who trains athletes|A bus for long journeys|coach|teach|train|guide
A fenced enclosure for livestock|An instrument filled with ink|pen|sty|nib|pot
The raised floor in a theatre|One part of a long process|stage|scene|phase|level
""",
    """
A legal right to an invention|Obvious or evident|patent|rights|permit|direct
A line of stitches|A layer of coal underground|seam|edge|vein|fold
A formal accusation|To replenish a battery|charge|accuse|refill|counts
A group of actors|To throw a fishing line|cast|crew|toss|reel
A heavy block that a blacksmith strikes|A tiny bone in the middle ear|anvil|forge|block|metal
The direction a ship is pointing|A title above a passage of text|heading|bearing|caption|compass
The part of a shirt measured for a collar|The long fretted part of a guitar|neck|body|head|fret
The amount paid for a journey|To get on, well or badly|fare|rate|cost|ride
A folded edge of fabric|To surround and restrict, with ‘in’|hem|rib|sew|pin
A small stream|To tolerate, as in allowing no delay|brook|creek|stand|allow
A building where coins are made|A herb served with lamb|mint|sage|bank|dill
A medieval mounted soldier's weapon|To pierce a blister with a sharp point|lance|sword|spear|prick
""",
)


def _cards():
    for level, bridges, senses in zip(LEVELS, _BRIDGES, _SENSES):
        for line in bridges.strip().splitlines():
            left, answer, right, *wrong = line.split()
            yield {
                "category": LINKS, "difficulty": level,
                "question": f"{left.upper()} + ? / ? + {right.upper()} — which {len(answer)}-letter word completes both?",
                "answer": answer, "incorrect_answers": wrong,
                "explanation": f"{left} + {answer} makes {left}{answer}. {answer} + {right} makes {answer}{right}.",
            }
        for line in senses.strip().splitlines():
            first, second, answer, *wrong = line.split("|")
            yield {
                "category": DOUBLE, "difficulty": level,
                "question": f"{first}. {second}. Which {len(answer)}-letter word fits both?",
                "answer": answer, "incorrect_answers": wrong,
                "explanation": f"{answer.upper()} fits both clues. {first} • {second}.",
            }


QUESTIONS = list(_cards())
