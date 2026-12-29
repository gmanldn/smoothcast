"""Original three-clue connections. Each prompt names the kind of link for typed play."""
from superquiz_older import parse

QUESTIONS = parse("""
# What Connects?:easy
Deuce, a grass court and the Wimbledon singles final. Which sport connects them?|Tennis|Cricket|Squash|Badminton|Deuce is the tie at 40–40 in a standard game at Wimbledon.
A bamboo rolling mat, vinegared rice and a sheet of nori. Which Japanese dish is taking shape?|Sushi|Ramen|Tempura|Udon|Roll the rice and filling inside the nori to make maki sushi.
A gondola, the Rialto Bridge and St Mark's Square. Which Italian city are we in?|Venice|Florence|Rome|Naples|The Rialto Bridge spans the Grand Canal in Venice.
A conductor, a string section and a brass section. What large musical ensemble brings them together?|Orchestra|Choir|Quartet|Brass band|A symphony orchestra also has woodwind and percussion sections.
A pawn, a knight and a king in check. Which board game connects them?|Chess|Draughts|Backgammon|Go|A knight can jump over other pieces to put the king in check.
A glass slipper, a pumpkin coach and a midnight deadline. Which fairy-tale heroine connects them?|Cinderella|Rapunzel|Snow White|Thumbelina|The coach changes back into a pumpkin at midnight in the familiar tale.
A tutu, pointe shoes and Swan Lake. Which form of dance connects them?|Ballet|Tap|Salsa|Tango|Pointe shoes allow ballet dancers to balance on the tips of their toes.
An easel, a palette and a canvas. Which art form is the artist preparing for?|Painting|Sculpture|Pottery|Weaving|The palette holds the colours and the easel supports the canvas.
A hive, a waggle dance and a honeycomb. Which insect connects them?|Honeybee|Butterfly|Ant|Dragonfly|A worker honeybee can dance to direct others to food.
A try, a scrum and the Six Nations. Which two-word sport connects them?|Rugby union|Rugby league|American football|Field hockey|The Six Nations is played under rugby union rules.
A thimble, a needle and a spool of thread. Which craft repairs a torn seam with these?|Sewing|Knitting|Crochet|Macramé|The thimble protects the finger that pushes the needle.
Cheddar, Brie and Gouda. Which dairy food connects the three names?|Cheese|Butter|Cream|Yoghurt|All three cheeses share their names with places in Europe.
# What Connects?:medium
A sold-out matinee, the wings and a curtain call. Which building usually houses all three?|Theatre|Library|Museum|Planetarium|Actors wait in the wings before stepping on stage to take a bow.
A yellow jersey, mountain stages and the peloton. Which famous French cycling race connects them?|Tour de France|Giro d’Italia|Vuelta a España|Paris–Roubaix|The yellow jersey identifies the overall race leader.
A shuttle, a loom and threads called warp and weft. Which craft connects them?|Weaving|Felting|Quilting|Embroidery|The shuttle carries the weft across the warp.
Giza, Luxor and Aswan. Which river flows past all three Egyptian cities?|Nile|Jordan|Tigris|Euphrates|Follow the Nile north from Aswan and you reach Luxor before Giza.
A wicketkeeper, a googly and a maiden over. Which sport ties them together?|Cricket|Baseball|Rounders|Softball|A googly is a deceptive delivery from a wrist spinner.
Chickpeas, tahini and lemon juice. Which smooth Middle Eastern chickpea dip connects them?|Hummus|Tzatziki|Guacamole|Baba ganoush|Tahini is the sesame paste blended into hummus.
A wedding ring, a group of musicians and a strip around a hat. Which four-letter word fits all three?|Band|Ring|Brim|Cord|A band can play music or encircle a hat.
A kiln, a wheel and a lump of clay. Which craft links all three?|Pottery|Carving|Spinning|Glassblowing|A potter shapes the clay on a wheel and fires the result in a kiln.
A treble clef, a tenor clef and a bass clef. Which four-stringed orchestral instrument held between the knees can use all three?|Cello|Violin|Flute|Trumpet|Cellists switch clefs to keep higher passages close to the staff.
A temple in Kyoto, a train to Osaka and a view of Mount Fuji. Which country connects these stops?|Japan|China|Thailand|South Korea|Kyoto, Osaka and Mount Fuji are all on the island of Honshu.
Pride and Prejudice, Emma and Persuasion. Which novelist connects the three titles?|Jane Austen|George Eliot|Mary Shelley|Charlotte Brontë|Persuasion was published after Jane Austen died.
A spare, a strike and a perfect score of 300. Which bowling game connects them?|Ten-pin bowling|Lawn bowls|Bocce|Pétanque|A perfect ten-pin game takes twelve consecutive strikes.
# What Connects?:hard
The Blue Period, Guernica and a studio in the Bateau-Lavoir. Which Spanish artist connects them?|Pablo Picasso|Salvador Dalí|Joan Miró|Francisco Goya|Picasso worked in the Paris studio complex decades before painting Guernica.
An épée, a foil and a sabre. Which Olympic sport gives each its own events?|Fencing|Shooting|Archery|Boxing|In épée the entire body is a valid target.
Between adagio and allegro, with seven letters and a walking pace. Which Italian tempo marking fits?|Andante|Presto|Largo|Vivace|Andante comes from the Italian verb andare, to go.
A purl, a dropped stitch and a cable needle. Which yarn craft connects them?|Knitting|Crochet|Tatting|Weaving|A cable needle holds stitches aside while others are knitted across them.
The Bosporus, the Golden Horn and the Grand Bazaar. Which city connects all three?|Istanbul|Athens|Izmir|Alexandria|The Golden Horn is an inlet on the European side of Istanbul.
A wax cylinder, a shellac disc and a vinyl LP. What did all three store for a listener to play back?|Sound|Film|Photographs|Text|A groove carries the recording on both cylinders and discs.
A cox, a stroke seat and the annual Oxford–Cambridge Boat Race. Which sport connects them?|Rowing|Sailing|Kayaking|Canoeing|The cox steers while the rower in the stroke seat sets the rhythm.
A queen called Titania, a weaver called Bottom and a mischievous Puck. Which Shakespeare play connects them?|A Midsummer Night's Dream|Twelfth Night|The Tempest|As You Like It|Puck gives Bottom the head of a donkey, and an enchanted Titania falls for him.
A croque monsieur, a lasagne and a cauliflower gratin can all use which French white mother sauce made from milk and a roux?|Béchamel|Velouté|Hollandaise|Espagnole|Milk gives béchamel its base. Velouté uses stock instead.
A hammer, a stirrup and an anvil. In which sense organ are three tiny bones named after them?|Ear|Eye|Nose|Tongue|The middle ear houses the malleus, stapes and incus.
A spinnaker, a jib and a mainsail. Which sport uses all three to harness the wind in a regatta?|Sailing|Surfing|Rowing|Diving|A spinnaker is a large sail used when the wind comes from behind or to the side.
A volcano called Hekla, a parliament called the Althing and a capital called Reykjavík. Which island country connects them?|Iceland|Ireland|Malta|Cyprus|The Althing first met at Thingvellir in Iceland.
""")
