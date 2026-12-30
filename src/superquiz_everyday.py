"""Original practical and culinary rounds. Distractors belong to the same subject.

Each line of ``_FOOD_HERITAGE`` ends with the number of the UNESCO entry its facts were checked
against on 30 December 2026: https://ich.unesco.org/en/RL/NUMBER. Only facts are used. The wording
is written for SmoothCast, under the project's licence. UNESCO's terms of use were not opened.

Each line of ``_SKILLS`` ends with the English Wikipedia article (or the page) its answer was checked
against on the same day. The article on each wrong answer was read too, to see that it is clearly wrong.
"""
from superquiz_older import parse

QUESTIONS = parse("""
# Everyday Skills:easy
Which flexible tool unrolls from a case to measure the width of a doorway and retracts afterwards?|Tape measure|Set square|Folding rule|Protractor|A spring pulls the marked strip back into its case.
A jumper label shows a hand dipping into a wash tub. Which washing method does it recommend?|Hand wash|Dry clean|Steam only|Machine wash|The hand inside the tub is the clue. A crossed-out tub means do not wash.
Which small metal cap protects your fingertip when you push a needle through denim?|Thimble|Bobbin|Buckle|Eyelet|The little dimples help stop the end of the needle slipping.
A recipe asks for 750 ml of stock. How many full 250 ml cups will you need?|3|2|4|5|Three lots of 250 ml make 750 ml.
Your bicycle tyre has two numbers followed by PSI on its sidewall. What do those numbers describe?|Pressure|Diameter|Tread depth|Wheel speed|PSI stands for pounds per square inch.
Which kitchen tool drains a whole pan of pasta through holes while keeping the pasta inside?|Colander|Ladle|Grater|Funnel|A colander has a perforated bowl so the cooking water drains away.
Which camera setting would you switch off to stop a bright burst of light reflecting in a window?|Flash|Zoom|Autofocus|Self-timer|Glass can reflect the flash straight back into the lens.
The point of a pencil has snapped. Which desk tool shaves away wood to expose a fresh point?|Sharpener|Eraser|Stapler|Hole punch|The blade cuts away a thin curl of wood as the pencil turns.
Which part of a zip travels up and down to bring the two rows of teeth together?|Slider|Stop|Tape|Tooth|The pull tab moves the slider, whose channels guide the teeth together.
Which tool with a forked end is designed to lever nails out as well as hammer them in?|Claw hammer|Rubber mallet|Club hammer|Ball-peen hammer|The curved claw acts as a lever against the wood.
# Everyday Skills:medium
A map scale is 1 to 50,000. How many kilometres does a four-centimetre path on the map represent?|2|0.2|20|5|Each centimetre stands for 500 metres, so four represent two kilometres.
A tailor says a skirt is cut on the bias. In which direction is the fabric cut relative to its grain?|Diagonally|Lengthwise|Crosswise|Along the selvedge|A true bias cut runs at 45 degrees and gives woven fabric more stretch.
Which small spool is wound with the lower thread of a typical lockstitch machine?|Bobbin|Spool pin|Presser foot|Needle plate|The bobbin supplies the lower thread that interlocks with the needle thread.
A photographer wants a sharp runner against a streaked background. What is the technique of moving the camera with the runner called?|Panning|Bracketing|Cropping|Vignetting|Following the runner during exposure lets the background blur with motion.
What is the gardening term for removing faded flowers to encourage more blooms?|Deadheading|Pricking out|Mulching|Grafting|Removing a spent flower can stop the plant putting energy into seed.
When painting a room, what is the term for brushing a neat edge beside the ceiling before using a roller?|Cutting in|Priming|Stippling|Distressing|The brush reaches the boundary that a roller would struggle to follow neatly.
A loaf has risen once. What is the final rise after shaping called in British baking?|Proving|Kneading|Scoring|Glazing|During the final prove, gas expands the shaped dough before baking.
Which part of a traditional door hinge slides through the interlocking knuckles to form the pivot?|Pin|Leaf|Latch|Strike plate|The leaves rotate around the hinge pin.
You turn a bolt with a spanner. Keeping the force perpendicular, what happens to the turning moment if you double the handle length and use the same force?|It doubles|It halves|It quadruples|It stays the same|Turning moment is force multiplied by perpendicular distance.
A 90-minute film starts at 23.45 with no breaks. At what time does it finish on a 24-hour clock?|01:15|00:45|01:45|00:15|Fifteen minutes takes you to midnight, leaving 75 minutes to run.
# Everyday Skills:hard
Which wood joint has flared pins and tails that resist being pulled apart at a drawer corner?|Dovetail|Butt joint|Mitre|Half lap|Each widening tail is trapped between matching pins.
A potter fires an unglazed clay bowl for the first time. What is this initial firing commonly called?|Bisque firing|Glaze firing|Lustre firing|Raku reduction|The first firing hardens the clay before a separate glaze firing.
A weaver moves a shuttle across the loom. What name is given to the crosswise thread it carries?|Weft|Warp|Selvedge|Heddle|The weft passes over and under the tensioned warp threads.
Which knot forms a fixed loop, with a traditional memory aid about a rabbit coming out of a hole and circling a tree?|Bowline|Reef knot|Clove hitch|Sheet bend|The rabbit is the free end and the tree is the standing part of the rope.
On a photographic lens, moving from f/4 to f/8 reduces the light by how many full stops at a fixed shutter speed?|2|1|3|4|The sequence goes from f/4 to f/5.6 to f/8. Each step halves the light.
What is the name of the narrow groove of material removed by a saw blade as it cuts?|Kerf|Bevel|Rebate|Chamfer|Allowing for the kerf matters when cutting several pieces from one board.
Which fabric repair replaces missing threads by weaving a small patch across a hole in a sock?|Darning|Basting|Hemming|Gathering|Darning builds a new mesh of threads across the gap.
A gardener joins a shoot of one variety to the roots of another. What is the upper shoot called?|Scion|Rootstock|Runner|Rhizome|In grafting the scion supplies the upper growth and the rootstock supplies the roots.
Which printmaking technique uses a carved block of linoleum with ink rolled over the raised surface?|Linocut|Etching|Lithography|Drypoint|The areas cut away stay free of ink in this relief process.
What is the term for the extra printed area extending beyond the trim line of a business card?|Bleed|Gutter|Leading|Kerning|Printing beyond the edge prevents a fine white border if the cut shifts slightly.
# World Flavours:easy
Which Mexican street food is a corn cob often served with lime, chilli and crumbled cheese?|Elote|Tamale|Burrito|Churro|Elote is corn on the cob. The kernels served loose in a cup are often called esquites.
A Greek tzatziki starts with thick yoghurt and garlic. Which cool green vegetable is usually grated into it?|Cucumber|Courgette|Celery|Green pepper|Squeezing the grated cucumber helps keep the dip thick.
A cook layers sheets of pasta with sauce in a deep rectangular dish. Which Italian favourite is going into the oven?|Lasagne|Risotto|Ravioli|Gnocchi|The broad sheets make separate layers that can be cut into portions.
Your waiter brings a Spanish tortilla cut into wedges. Which vegetable is the main partner to eggs in a tortilla de patatas?|Potato|Tomato|Carrot|Aubergine|The potatoes soften in oil before the eggs set around them.
A baker in Beirut sprinkles za’atar mixed with oil on flatbread. Which small pale seeds give the blend a nutty crunch?|Sesame seeds|Pumpkin seeds|Poppy seeds|Sunflower seeds|Toasted sesame is a common partner to herbs and tart sumac in za’atar.
What thin round flatbread is folded around the filling of a Mexican taco?|Tortilla|Pitta|Naan|Lavash|A soft corn tortilla is the traditional wrapper for many tacos.
A Japanese lunch arrives in a box divided into compartments for rice, vegetables and other dishes. What is this packed lunch called?|Bento|Tempura|Soba|Yakitori|A bento gathers several parts of a meal into one portable box.
Which Italian salad alternates slices of tomato and mozzarella with fresh basil and shares its name with the island of Capri?|Caprese|Panzanella|Waldorf|Niçoise|Insalata caprese means a salad in the style of Capri.
A stack of pancakes in Quebec is drizzled with syrup made from the sap of which tree?|Maple|Oak|Walnut|Apple|The sap of sugar maples is concentrated by removing water.
In a bakery in Lisbon, which sweet filling sits inside the flaky shell of a pastel de nata?|Custard|Marzipan|Cherry jam|Chocolate mousse|A hot oven gives the egg custard its characteristic browned spots.
# World Flavours:medium
Which West African rice dish is named after the historic Wolof empire and inspires a friendly rivalry between Ghana and Nigeria?|Jollof rice|Pilau|Biryani|Nasi goreng|Tomatoes and peppers give many versions of jollof their deep red colour.
A Vietnamese menu offers phở. What are its traditional flat noodles made from?|Rice|Buckwheat|Mung beans|Wheat|Bánh phở are flat rice noodles served in fragrant broth.
Which Georgian dish has a boat-shaped Adjarian version filled with cheese and topped with an egg?|Khachapuri|Khinkali|Lobio|Pkhali|Adjarian khachapuri leaves the centre open for the cheese, egg and butter.
What is the name of the spongy sour flatbread used to scoop up stews in Ethiopia and Eritrea?|Injera|Chapati|Focaccia|Arepa|Fermented batter forms tiny holes as the bread cooks on a hot surface.
Which Brazilian stew combines black beans with a selection of meats and is often served with rice and orange slices?|Feijoada|Moqueca|Vatapá|Farofa|The name comes from feijão, the Portuguese word for bean.
Which Indonesian dish combines vegetables, often with tofu and boiled eggs, under a rich peanut dressing?|Gado-gado|Rendang|Soto ayam|Nasi goreng|The name suggests a mixture, with peanut sauce tying the ingredients together.
A Lebanese tabbouleh is green with chopped parsley. Which cracked wheat is traditionally mixed through it?|Bulgur|Couscous|Freekeh|Semolina|Bulgur is wheat that has been parboiled, dried and cracked.
What is the Filipino cooking method and dish in which ingredients are commonly braised in vinegar, garlic and soy sauce?|Adobo|Sinigang|Kare-kare|Pancit|Vinegar provides the characteristic sharpness of Filipino adobo.
A Moroccan stew arrives under a conical earthenware lid. Which word names both the pot and its contents?|Tagine|Couscous|Harira|Pastilla|Condensation forms inside the tall lid and drips back onto the food.
Which Peruvian dish traditionally cures pieces of raw fish in citrus juice and is served with accompaniments such as sweet potato?|Ceviche|Lomo saltado|Anticuchos|Causa|The acid changes the proteins in the fish, giving the surface a firmer texture.
# World Flavours:hard
What is the Persian name for the golden crust prized at the bottom of a pot of rice?|Tahdig|Kuku|Ash|Kofta|Tahdig literally refers to the bottom of the pot.
Which Japanese citrus fruit is traditionally combined with chilli and salt in a condiment whose name ends in kosho?|Yuzu|Sudachi|Calamansi|Kumquat|The peel is combined with chilli and salt in this punchy condiment.
In a traditional Hawaiian poi, which starchy root crop is cooked and pounded into a paste?|Taro|Cassava|Yam|Potato|The corm of the taro plant is pounded with water to the desired consistency.
In Spanish cooking, which smoky red spice from La Vera is made from peppers dried over wood fires?|Pimentón|Sumac|Annatto|Aleppo pepper|Oak smoke gives the dried peppers of La Vera their distinctive aroma.
What is the toasted ground rice powder that gives many Lao larb salads their nutty crunch called?|Khao khua|Garam masala|Dukkah|Furikake|Dry-toasted rice is ground into coarse grains just before serving.
Which Mexican sauce takes its name from the Nahuatl word for sauce and has a celebrated poblano version containing chocolate?|Mole|Salsa verde|Pico de gallo|Chimichurri|Mole poblano combines dried chillies, spices and other ingredients with chocolate.
Which Italian island is associated with the sheep's milk cheese Fiore Sardo?|Sardinia|Sicily|Capri|Elba|Fiore Sardo is a traditional Sardinian pecorino.
Which fermented fish sauce from ancient Rome was traded in amphorae across the Mediterranean?|Garum|Verjuice|Gremolata|Tapenade|Salted fish produced a liquid seasoning that travelled widely in pottery vessels.
What is the name of the thin fermented rice and coconut milk pancake with a bowl shape in Sri Lanka, in English?|Hopper|Dosa|Idli|Paratha|The batter is swirled around a small curved pan to make a crisp rim and soft centre.
Which spice gives Swedish lussekatter buns their golden colour for St Lucia's Day?|Saffron|Turmeric|Cardamom|Cinnamon|The strands colour the dough for these curled December buns.
""")

_FOOD_HERITAGE = """
# World Flavours:easy
A pizza maker in Naples turns the pizza round as it bakes. What burns in the traditional oven?|Wood|Coal|Gas|Peat|The baker of a Neapolitan pizza is called a pizzaiuolo.|00722
Thin sheets of pastry are layered with chopped nuts, baked, then soaked in syrup or honey. Which dessert is this?|Baklava|Croissant|Tiramisu|Cannoli|Walnuts and pistachios are both used, and the shape of the pieces varies from place to place.|02411
Tomyum kung is a spicy and sour soup from Thailand. Which shellfish goes into it?|Prawns|Mussels|Crab|Oysters|They are boiled with lemongrass, lime leaves, galangal and shallots.|01879
A cook in Tunisia makes harissa. What is dried in the sun and then ground to a paste?|Chilli peppers|Carrots|Aubergines|Dates|Salt, garlic and coriander season the paste.|01710
# World Flavours:medium
Which Egyptian dish, often sold from street carts, combines rice, pasta, black lentils and fried onions?|Koshary|Ful medames|Molokhia|Falafel|Vinegar, garlic and hot sauce are added to taste.|02278
Mansaf is the festive dish of Jordan. The meat is boiled with spices in a sauce made from what?|Yogurt|Tomatoes|Tahini|Coconut milk|It is served with rice over a layer of thin bread.|01849
Attiéké is a staple of Côte d'Ivoire, made by steaming. Which root crop is it made from?|Cassava|Yam|Taro|Sweet potato|The crop is ground and mixed with a fermented portion before steaming.|02086
Mulgi puder, a daily dish in the Mulgimaa region of Estonia, mashes potatoes together with which grain?|Barley|Rye|Oats|Millet|Families often cook enough for several days, because the flavour improves.|02081
# World Flavours:hard
Which sweet red wine comes from villages on the southern slopes of the Troodos mountains in Cyprus?|Commandaria|Retsina|Marsala|Madeira|The grapes are picked late and dried in the sun, and the wine ages in oak barrels.|02288
What is the name of the mould that Japanese sake makers use to turn starch into sugar?|Koji|Natto|Mirin|Dashi|Brewers watch the temperature and humidity closely while it grows.|01977
Raengmyon is a dish of cold noodles from Pyongyang. What are the noodles mainly made from?|Buckwheat|Rice|Mung beans|Sweet potato|They come in a brass bowl, under cool meat stock or radish kimchi juice.|01695
Women in Tajikistan sing as they take turns to stir sumanak for the Navruz festival. Which sprouted grain goes into the pot?|Wheat|Barley|Millet|Rye|The sprouts stand for new life in spring. The juice can boil for ten hours.|02336
# World Flavours:easy
Which trained animal helps truffle hunters in Italy to find the fungus underground?|Dog|Cat|Falcon|Goat|The hunter then lifts the truffle with a special spade that spares the soil.|01395
Semolina is rolled by hand into tiny grains, then steamed. Which North African dish is this?|Couscous|Risotto|Paella|Polenta|Vegetables and meats go with it, depending on the region and the season.|01602
Asturias in Spain is proud of its natural cider. Which fruit is fermented to make it?|Apple|Plum|Cherry|Apricot|The orchards are a familiar part of the landscape there.|01959
In which city-state do people from many cultures share meals at hawker centres?|Singapore|Monaco|San Marino|Vatican City|The centres grew out of street food.|01568
Finely ground beans, cold water and sugar are heated slowly in a small pot until they foam. Which drink is it?|Turkish coffee|Matcha|Hot chocolate|Mint tea|It comes in a small cup with a glass of water.|00645
Which food is fermented with certain bacteria to make yogurt?|Milk|Flour|Honey|Eggs|A spoonful from an earlier batch can supply the bacteria.|02285
# World Flavours:medium
Leaves or vegetables are filled with rice, meat and spices to make dolma. What does the Turkic word behind the name mean?|Stuffed|Rolled|Shared|Steamed|The name is short for doldurma.|01188
Wine in Georgia can ferment underground for months in a qvevri. What is a qvevri?|An earthenware vessel|An oak barrel|A copper still|A leather bag|It is shaped like an egg, sealed and buried.|00870
Haitians eat soup joumou on 1 January, their Independence Day. Which vegetable gives the soup its name?|Pumpkin|Okra|Spinach|Leek|The soup was once kept for slave owners. It became a symbol of freedom.|01853
Nsima is a thick porridge at the heart of meals in Malawi. Which flour is it made from?|Maize|Rice|Wheat|Chickpea|The meal is shared, and there are customs about how to eat it.|01292
A saying holds that guests may leave only after the host has offered palov, a dish of rice, meat and vegetables. Which country is this?|Uzbekistan|Portugal|Ethiopia|Norway|Palov is eaten on ordinary days as well as at weddings and new year.|01166
Serbian šljivovica is distilled in copper and often aged in oak. Which fruit is it made from?|Plum|Pear|Cherry|Quince|A second distillation makes a stronger brandy.|01882
# World Flavours:hard
Il-ftira is a flattened sourdough loaf, halved and filled with tuna, olives and capers. Which island country is it from?|Malta|Cyprus|Iceland|Bahrain|Skilled bakers still shape it by hand.|01580
Maksym is a thick fermented drink made from flour roasted in sheep fat. In which country is it popular?|Kyrgyzstan|Portugal|Vietnam|Finland|The flour is usually wheat, barley or corn.|02123
Boiled taro and banana are pounded to a smooth paste and served with a palm oil soup. Which dish of Cameroon is this?|Achu|Injera|Jollof|Tagine|Wooden mortars and bamboo pestles do the work, and green plantain leaves can serve as plates.|02428
Into how many main categories, from green to black, do Chinese producers sort their tea?|Six|Four|Eight|Ten|They are green, yellow, dark, white, oolong and black.|01884
At an Arabic coffee gathering, what does a guest do with the cup to show they have had enough?|Shakes it|Taps it with a spoon|Fills it with water|Drops a coin in it|Older people and guests are served first, and the coffee is poured with the right hand.|02111
What is the Japanese word for the country's traditional food culture, seen at its fullest in New Year dishes?|Washoku|Omotenashi|Ikebana|Kintsugi|Families pound rice cakes and prepare dishes that each have a meaning.|00869
"""
QUESTIONS += parse(_FOOD_HERITAGE)

_SKILLS = """
# Everyday Skills:easy
Which tool has a pointed metal spiral that you twist into the stopper of a wine bottle?|Corkscrew|Can opener|Nutcracker|Whisk|The spiral is often called the worm.|Corkscrew
Which cylinder-shaped kitchen tool do you use to flatten dough?|Rolling pin|Whisk|Sieve|Nutcracker|Some have a handle at each end. Others are plain rods.|Rolling pin
Which kitchen tool has wire loops for beating air into egg whites?|Whisk|Spatula|Sieve|Rolling pin|The loops come in different shapes for different jobs.|Whisk
Which small L-shaped tool turns a bolt that has a six-sided hole in its head?|Hex key|Pliers|Chisel|Calipers|It is also called an Allen key.|Hex key
What do you push by two handles at the back while its load rests over a single wheel?|Wheelbarrow|Stretcher|Shopping trolley|Hand truck|The wheel and the person share the weight of the load.|Wheelbarrow
Which device switches the heating on and off to keep a room near the temperature you choose?|Thermostat|Smoke alarm|Hygrometer|Surge protector|Ovens and water heaters can have one too.|Thermostat
Which craft makes fabric by pulling loops of yarn through each other with one hand-held hook?|Crochet|Knitting|Weaving|Macramé|The name comes from a French word for a hook.|Crochet
What is the folded and stitched edge at the bottom of a skirt called?|Hem|Dart|Seam|Selvedge|Folding the edge under stops the cloth unravelling.|Hem
Which tool has a fine mesh that catches lumps when you shake flour through it?|Sieve|Spatula|Rolling pin|Whisk|The word sift comes from its name.|Sieve
You have just burned your hand on a hot pan. Which of these should go on it, according to the NHS?|Cool running water|Butter|Cooking oil|Face cream|The advice is to cool it for 20 minutes, and to keep creams, oils and butter off it.|https://www.nhs.uk/conditions/burns-and-scalds/treatment/
# Everyday Skills:medium
A cook browns meat, then simmers it slowly in a covered pot with a little liquid. What is this method called?|Braising|Sautéing|Poaching|Blanching|Stewing is similar but uses more liquid.|Braising
A cook spoons the pan juices over a joint as it roasts. What is this called?|Basting|Deglazing|Marinating|Reducing|A sauce or a marinade can be used in the same way.|Basting (cooking)
Browned bits are stuck to a frying pan. What is adding liquid to dissolve them into a sauce called?|Deglazing|Poaching|Marinating|Blanching|The browned bits add flavour to sauces, soups and gravies.|Deglazing (cooking)
A cook cuts carrots into long thin strips like matchsticks. What is this cut called?|Julienne|Brunoise|Chiffonade|Mince|Squaring off the carrot first makes even strips easier.|Julienning
Which material fills the gaps between bathroom tiles?|Grout|Primer|Varnish|Solder|It flows like a liquid at first, then sets hard.|Grout
Which coating goes on bare wood first to help the paint stick?|Primer|Varnish|Grout|Solder|It also protects the wood and helps the paint last.|Primer (paint)
Two strips of a picture frame are each cut at 45 degrees and meet at a corner. Which joint is this?|Mitre|Butt|Dovetail|Mortise and tenon|The two angled cuts add up to a right angle.|Miter joint
Which stitched fold tapers to a point and shapes cloth to the body?|Dart|Hem|Seam|Selvedge|It works like taking a wedge out of the cloth and closing the gap.|Dart (sewing)
Which U-shaped bend under a sink holds water that keeps sewer gases out?|Trap|Flange|Check valve|Thermostat|Waste water can still pass through it.|Trap (plumbing)
Which process joins two pieces of metal with a melted filler, as on a circuit board?|Soldering|Riveting|Forging|Reaming|The filler cools and sets to make the joint.|Soldering
# Everyday Skills:hard
What is the self-finished edge of a woven cloth called?|Selvedge|Hem|Dart|Overlock|It runs along the length of the cloth and needs no stitching to stop it fraying.|Selvage
Which knot is suited to joining two ropes of different thickness?|Sheet bend|Bowline|Clove hitch|Figure-eight|The thicker rope makes the bend and the thinner one wraps around it.|Sheet bend
A proofreader wants a marked change to be ignored. Which Latin word do they write?|Stet|Sic|Ibid.|Erratum|It means let it stand.|Stet
What do typographers call adjusting the space between one particular pair of letters?|Kerning|Leading|Tracking|Hyphenation|Tracking changes the spacing across a whole run of letters.|Kerning
Which cone-shaped hole lets the head of a screw sit flush with the surface?|Countersink|Counterbore|Flange|Rivet|A counterbore has a flat bottom instead.|Countersink
Which tool cuts a screw thread on the inside of a hole?|Tap|Die|Reamer|Chisel|Its partner cuts the thread on the outside of a bolt.|Tap and die
Which safety device cuts the power when the currents in the line and neutral wires do not match?|Residual-current device|Fuse|Surge protector|Transformer|A mismatch means that some current is leaking to earth.|Residual-current device
What do photographers call the range of distances that look acceptably sharp in a picture?|Depth of field|Focal length|Shutter speed|Colour balance|It lies between the nearest and farthest objects in focus.|Depth of field
Which kind of valve lets water flow in one direction only, without anyone turning it?|Check valve|Gate valve|Globe valve|Ball valve|It is also called a non-return valve.|Check valve
What is the weight on a string that decorators use to mark a true vertical line?|Plumb bob|Spirit level|Caliper|Altimeter|It usually has a pointed tip.|Plumb bob
"""

QUESTIONS += parse(_SKILLS)
