"""Authored offline top-ups for the seven topics that shipped with eight questions (#9862). Data only.

One question per line: ``prompt|answer|wrong|wrong|wrong|explanation``, in blocks headed ``# Category:level``.
``superquiz_older`` parses it.
"""
from __future__ import annotations

DATA = """
# Film & TV:easy
In Disney's The Lion King (1994), what is the name of Simba's father?|Mufasa|Scar|Rafiki|Zazu|Mufasa is king of the Pride Lands until Scar betrays him.
In Shrek, what kind of animal is Shrek's talkative companion?|A donkey|A horse|A goat|A dragon|Eddie Murphy voices Donkey.
In Toy Story, what kind of toy is Woody?|A cowboy sheriff|A space ranger|A toy soldier|A robot|Woody is a pull-string cowboy doll.
In Disney's Aladdin, what does Aladdin rub to summon the Genie?|A lamp|A ring|A bottle|A mirror|The lamp is found in the Cave of Wonders.
What is the name of the forgetful blue fish voiced by Ellen DeGeneres?|Dory|Marlin|Gill|Bruce|She later starred in her own sequel.
Which animated family lives in the town of Springfield?|The Simpsons|The Flintstones|The Jetsons|The Griffins|The Simpsons has been set in Springfield since it began.
In Disney's Cinderella, what does the Fairy Godmother turn into a coach?|A pumpkin|A melon|An apple|A turnip|The spell ends at midnight.
Which Disney heroine gives up her voice in exchange for legs?|Ariel|Belle|Jasmine|Aurora|She appears in The Little Mermaid (1989).
In Star Wars, which villain is revealed to be Luke Skywalker's father?|Darth Vader|Darth Maul|Count Dooku|Grand Moff Tarkin|The revelation comes in The Empire Strikes Back.
Which Disney film features a baby elephant who flies using his huge ears?|Dumbo|Bambi|Tarzan|Robin Hood|It was released in 1941.
In Despicable Me, what are Gru's small yellow helpers called?|Minions|Smurfs|Oompa-Loompas|Gremlins|They later starred in their own films.
What is the name of the tiny fairy from Neverland?|Tinker Bell|Wendy|Tiger Lily|Nana|She scatters pixie dust.
In the animated series with Scooby-Doo, what kind of animal is Scooby?|A dog|A cat|A horse|A mouse|Scooby-Doo is a Great Dane.
In E.T. the Extra-Terrestrial, what does E.T. want to do?|Phone home|Win a race|Find treasure|Become a film star|The phrase about phoning home became famous.
Which Pixar film features a rat who wants to be a chef?|Ratatouille|Flushed Away|Stuart Little|An American Tail|Remy cooks in a Paris restaurant.
What is the name of Walt Disney's famous cartoon mouse?|Mickey|Jerry|Speedy|Stuart|He starred in Steamboat Willie in 1928.
In Mary Poppins, what object does Mary use to help her fly?|An umbrella|A broomstick|A carpet|A balloon|She arrives carried by her umbrella.
# Film & TV:medium
Who directed the 1975 film One Flew Over the Cuckoo's Nest?|Miloš Forman|Roman Polanski|Sidney Lumet|Hal Ashby|The film stars Jack Nicholson.
In Casablanca, who plays the nightclub owner Rick Blaine?|Humphrey Bogart|Cary Grant|James Stewart|Clark Gable|Bogart starred opposite Ingrid Bergman.
Which 1994 film is narrated by a man sitting on a bench with a box of chocolates?|Forrest Gump|Big|Rain Man|The Terminal|Tom Hanks plays the title role.
Which actor played Captain Jack Sparrow in Pirates of the Caribbean?|Johnny Depp|Orlando Bloom|Geoffrey Rush|Javier Bardem|The first film appeared in 2003.
Who directed the 1998 war film The Thin Red Line?|Terrence Malick|Oliver Stone|Michael Cimino|Francis Ford Coppola|It is set during the Guadalcanal campaign.
What is the name of the coffee house where the characters of Friends gather?|Central Perk|Monk's Café|MacLaren's|The Peach Pit|Central Perk is the group's regular meeting place.
Which actress played Holly Golightly in Breakfast at Tiffany's?|Audrey Hepburn|Grace Kelly|Doris Day|Marilyn Monroe|The film was released in 1961.
In The Godfather, what is the surname of the crime family led by Vito?|Corleone|Soprano|Tattaglia|Barzini|Marlon Brando plays Vito Corleone.
Which actress played Hermione Granger in the Harry Potter films?|Emma Watson|Emma Stone|Keira Knightley|Natalie Portman|She was a child when the series began.
In Back to the Future, what make of car is turned into a time machine?|DeLorean|Ferrari|Porsche|Cadillac|Doc Brown builds the machine into a DeLorean.
Which British comedy troupe made Life of Brian?|Monty Python|The Goons|The Goodies|Beyond the Fringe|The troupe's members played many roles each.
What is the name of the main pub in EastEnders?|The Queen Vic|The Rovers Return|The Woolpack|The Bull|Its full name is The Queen Victoria.
Which 1965 musical film includes the song My Favourite Things?|The Sound of Music|Oliver!|My Fair Lady|Funny Girl|Julie Andrews plays Maria.
Which American sitcom follows a psychiatrist who hosts a radio show in Seattle?|Frasier|Cheers|Taxi|Night Court|Kelsey Grammer plays the title role.
In The Matrix, which colour pill does Neo take to learn the truth?|Red|Blue|Green|Yellow|Morpheus offers him a choice of two pills.
Which actor played Indiana Jones in Raiders of the Lost Ark?|Harrison Ford|Tom Selleck|Kurt Russell|Michael Douglas|Ford played the adventurous archaeologist.
What is the name of the fictional African nation ruled by Black Panther?|Wakanda|Zamunda|Genovia|Latveria|Wakanda is the hidden home of T'Challa.
# Film & TV:hard
Who directed the Japanese film Seven Samurai?|Akira Kurosawa|Yasujirō Ozu|Kenji Mizoguchi|Masaki Kobayashi|Kurosawa's 1954 epic inspired The Magnificent Seven.
Which 1927 silent film by Fritz Lang depicts a divided futuristic city?|Metropolis|Nosferatu|M|The Cabinet of Dr. Caligari|Its imagery influenced much later science fiction.
Which director made the 1960 Italian film L'Avventura?|Michelangelo Antonioni|Federico Fellini|Luchino Visconti|Pier Paolo Pasolini|Monica Vitti stars in it.
Which director made the 1954 Italian film La Strada?|Federico Fellini|Vittorio De Sica|Roberto Rossellini|Luchino Visconti|Giulietta Masina plays Gelsomina.
Who composed the score for Sergio Leone's The Good, the Bad and the Ugly?|Ennio Morricone|Nino Rota|Bernard Herrmann|Lalo Schifrin|Morricone worked with Leone on several westerns.
Which director made the 1966 film Andrei Rublev?|Andrei Tarkovsky|Sergei Parajanov|Mikhail Kalatozov|Elem Klimov|It follows a medieval icon painter.
Who directed the 1927 silent epic Napoléon?|Abel Gance|Marcel L'Herbier|Louis Feuillade|Jacques Feyder|Its finale uses three screens side by side.
Which director made the 1963 film The Leopard?|Luchino Visconti|Vittorio De Sica|Roberto Rossellini|Francesco Rosi|Burt Lancaster plays a Sicilian prince.
Who wrote the screenplay for Chinatown (1974)?|Robert Towne|William Goldman|Paul Schrader|Buck Henry|The script won an Academy Award.
Which film won the first Academy Award for Best Animated Feature?|Shrek|Monsters, Inc.|Jimmy Neutron: Boy Genius|Toy Story|The category began with films of 2001.
Which cinematographer shot Citizen Kane?|Gregg Toland|James Wong Howe|Stanley Cortez|Karl Freund|The film is noted for its deep focus.
Which British television serial of 1967 follows a resigned agent held in the Village?|The Prisoner|Danger Man|The Avengers|Adam Adamant Lives!|Patrick McGoohan played Number Six.
In Vertigo, which actor plays the former detective Scottie Ferguson?|James Stewart|Cary Grant|Gregory Peck|Henry Fonda|Stewart starred opposite Kim Novak.
Which director made the 1939 French film The Rules of the Game?|Jean Renoir|Marcel Carné|Jean Vigo|René Clair|Renoir also acts in it.
Who co-directed the 1948 film The Red Shoes with Emeric Pressburger?|Michael Powell|David Lean|Carol Reed|Alexander Korda|The pair worked together as The Archers.
Which Polish director made Ashes and Diamonds (1958)?|Andrzej Wajda|Krzysztof Kieślowski|Roman Polanski|Andrzej Munk|Zbigniew Cybulski stars in it.
Who directed the 1972 film Aguirre, the Wrath of God?|Werner Herzog|Rainer Werner Fassbinder|Wim Wenders|Volker Schlöndorff|Klaus Kinski plays Aguirre.
Which 1941 film noir has Sam Spade hunting for a jewelled bird statuette?|The Maltese Falcon|The Big Sleep|Double Indemnity|Laura|John Huston directed it.
# Games:easy
What colour are the houses in Monopoly?|Green|Red|Blue|Yellow|Houses are green and hotels are red.
How many players play a game of chess against each other?|Two|Three|Four|Six|Standard chess is a two-player game.
In a standard deck of playing cards, how many suits are there?|Four|Two|Three|Five|The suits are clubs, diamonds, hearts and spades.
Which video game character is a plumber in red with a moustache?|Mario|Sonic|Link|Kirby|Mario is Nintendo's mascot.
In noughts and crosses, how many marks in a row win?|Three|Two|Five|Six|The game is played on a three by three grid.
Which game involves fitting falling four-block shapes into complete rows?|Tetris|Pong|Snake|Breakout|Completed rows disappear from the screen.
In draughts, what does a piece become on reaching the far side?|A king|A queen|A bishop|A rook|A crowned piece may move backwards.
Which creature does the player steer in the classic game that grows longer as it eats?|A snake|A frog|A mouse|A fish|Snake ends when it hits itself or a wall.
In Pac-Man, what chases the player around the maze?|Ghosts|Aliens|Robots|Dragons|Eating a power pellet turns the tables.
In Monopoly, what dice result releases a player from jail without paying?|A double|A total of seven|Any six|A total of twelve only|Rolling a double frees the player.
In a game of darts, what is the centre of the board called?|The bullseye|The jackpot|The wicket|The pocket|The bull has an inner and outer ring.
Which children's game uses the hand shapes of a stone, a sheet and a cutting tool?|Rock paper scissors|Hopscotch|Tag|Conkers|Each shape beats one and loses to another.
In Sonic games, what kind of animal is Sonic?|A hedgehog|A fox|An echidna|A porcupine|Sonic is known for running very fast.
Which game has players spell words on a board using lettered tiles?|Scrabble|Boggle|Hangman|Mastermind|Tiles score according to their letters.
In Jenga, what do players remove from a tower?|Wooden blocks|Marbles|Cards|Plastic straws|The loser is whoever makes the tower fall.
In which game do players use a long cue to knock balls into pockets?|Pool|Darts|Skittles|Bowls|A white cue ball is struck first.
Which game has players guess a hidden word letter by letter while a drawing grows?|Hangman|Boggle|Pictionary|Mastermind|Each wrong guess adds to the drawing.
# Games:medium
In chess, which piece can move any number of squares diagonally and in straight lines?|Queen|Rook|Bishop|King|The queen combines rook and bishop movement.
How many squares are on a Scrabble board?|225|196|256|289|The standard board is 15 by 15.
In poker, which hand is five cards of one suit that are not in sequence?|Flush|Straight|Full house|Two pair|Sequence does not matter for a flush.
Which company created the Mario series?|Nintendo|Sega|Atari|Capcom|Mario first appeared in Donkey Kong.
In Monopoly, how much money is normally collected for passing Go in the US edition?|$200|$100|$500|$150|Passing Go pays a salary.
In which chess move do the king and a rook move in the same turn?|Castling|Promotion|Forking|Pinning|It can be made on either side of the board.
Which game is played by placing black and white discs that flip the opponent's discs?|Reversi|Mahjong|Go|Nine men's morris|Surrounded lines of discs change colour.
Who is the usual protagonist of The Legend of Zelda games?|Link|Zelda|Ganon|Epona|Zelda is the princess, not the player hero.
In bridge, what is bidding and winning all thirteen tricks called?|Grand slam|Small slam|Game|Rubber|A small slam is twelve tricks.
How many pieces does each player start with in backgammon?|15|12|16|10|Each side has fifteen checkers.
In Cluedo, which item is one of the original murder weapons?|Candlestick|Crossbow|Chainsaw|Harpoon|The candlestick is one of six classic weapons.
Which game features the Creeper, a green exploding creature?|Minecraft|Terraria|Roblox|Fortnite|Creepers hiss before they explode.
In snooker, how many red balls are used at the start of a full frame?|15|10|12|21|The reds are racked in a triangle.
In cribbage, what is used to keep score?|A pegboard|A scoreboard slate|Poker chips|An abacus|Players move pegs along holes.
Which tile game is traditionally played with suits of bamboos, characters and dots?|Mahjong|Dominoes|Rummikub|Triominoes|It originated in China.
In a double-six domino set, how many tiles are there?|28|21|36|55|Every pairing from blank to six appears once.
In Pokémon, what type is Pikachu?|Electric|Fire|Water|Grass|Pikachu is a well-known Electric type.
# Games:hard
In Go, what is the name for the extra points White receives for moving second?|Komi|Atari|Seki|Joseki|Komi offsets Black's first-move advantage.
Which chess move lets a pawn capture an enemy pawn that has just advanced two squares past it?|En passant|Castling|Underpromotion|Zugzwang|The capture is only allowed immediately.
Who designed the original version of Tetris?|Alexey Pajitnov|Shigeru Miyamoto|Gunpei Yokoi|Nolan Bushnell|Pajitnov created it in the Soviet Union.
Who invented the twisty puzzle first sold in Hungary as the Magic Cube?|Ernő Rubik|Martin Gardner|John Conway|Sam Loyd|Rubik was a Hungarian architecture lecturer.
How many cards are in a standard tarot deck?|78|52|64|72|It has 22 major and 56 minor cards.
Which mathematician devised the cellular automaton called the Game of Life?|John Conway|Alan Turing|John von Neumann|Stanislaw Ulam|Conway published its rules around 1970.
In contract bridge, which suit ranks highest in bidding?|Spades|Hearts|Diamonds|Clubs|Only no-trump ranks above spades.
What is the chess term for being obliged to move when every move worsens your position?|Zugzwang|Zwischenzug|Fianchetto|Skewer|It is common in endgames.
How many pips are there in total on a double-six domino set?|168|144|196|121|Each number from blank to six appears eight times.
In Go, what is the term for a group or stone with only one liberty left?|Atari|Komi|Ko|Tesuji|The group can be captured next move.
How many points is a single Q tile worth in standard English Scrabble?|10|8|5|4|Q and Z are each worth ten.
Which 1962 computer game, written at MIT, pitted two spaceships around a star?|Spacewar!|Pong|Asteroids|Computer Space|It ran on the PDP-1.
In backgammon, what is a single unprotected checker called?|A blot|A prime|An anchor|A pip|A blot can be hit and sent to the bar.
Which ancient Egyptian board game was buried with Tutankhamun?|Senet|Mancala|Pachisi|Go|Several senet boards were found in his tomb.
In a standard deck, which king is traditionally depicted without a moustache?|King of hearts|King of spades|King of clubs|King of diamonds|The design quirk is found on French-suited English decks.
What does a chess player traditionally say before adjusting a piece without moving it?|J'adoube|En prise|Gambit|Luft|It is French for 'I adjust'.
Which Japanese game of generals lets captured pieces be returned to the board?|Shogi|Xiangqi|Go|Janggi|Drops are central to shogi strategy.
In Diplomacy, the classic board game, in which year does play begin?|1901|1914|1871|1936|Each power starts in spring of that year.
# Animals:easy
What is a baby cat called?|Kitten|Puppy|Cub|Foal|Young domestic cats are kittens.
Which animal is known for its long trunk?|Elephant|Giraffe|Rhinoceros|Hippopotamus|The trunk is used to breathe, grasp and drink.
Which bird cannot fly and lives largely in the Southern Hemisphere, swimming for its food?|Penguin|Pigeon|Swallow|Eagle|Penguins use their wings as flippers.
What is a young dog called?|Puppy|Kitten|Calf|Lamb|Young dogs are puppies.
Which animal is famous for its black and white stripes?|Zebra|Lion|Camel|Bear|Each zebra's stripe pattern is unique.
What do bees make that people eat?|Honey|Silk|Milk|Wool|Bees turn nectar into honey.
Which animal has the longest neck?|Giraffe|Ostrich|Camel|Horse|Giraffes browse high in trees.
What is a young sheep called?|Lamb|Kid|Calf|Piglet|A kid is a young goat.
Which animal hops and carries its young in a pouch?|Kangaroo|Rabbit|Frog|Hare|The young develop in the mother's pouch.
What does a tadpole grow into?|Frog|Fish|Snail|Dragonfly|Tadpoles undergo metamorphosis.
Which animal is often called the king of the jungle?|Lion|Tiger|Gorilla|Leopard|The nickname is traditional, though lions favour savanna.
How many pairs of wings does a dragonfly have?|Two|One|Three|Four|Its two pairs can beat independently.
Which large marine animal breathes air through a blowhole?|Whale|Shark|Tuna|Stingray|Whales are mammals.
What is a group of fish swimming together in a coordinated way called?|A school|A herd|A pack|A pride|Schooling helps fish avoid predators.
Which farm animal gives us wool?|Sheep|Pig|Hen|Duck|Sheep are shorn for their fleece.
Which reptile carries a hard shell into which it can withdraw?|Tortoise|Lizard|Crocodile|Snake|The shell is part of its skeleton.
Which animal often sleeps hanging upside down by its feet?|Bat|Owl|Otter|Hedgehog|A bat's tendons let it hang with little effort.
# Animals:medium
What is a group of geese on the ground traditionally called?|A gaggle|A parliament|A pod|A colony|In flight they are often called a skein.
What is a group of kangaroos commonly called?|A mob|A pride|A pod|A colony|Large mobs share grazing areas.
What is the largest living species of rodent?|Capybara|Beaver|Porcupine|Marmot|It lives near water in South America.
What is a network of rabbit burrows called?|A warren|A sett|A drey|A holt|Badgers live in setts.
What is an animal that eats both plants and meat called?|Omnivore|Herbivore|Carnivore|Insectivore|Pigs and bears are examples.
Which class of animals do frogs and salamanders belong to?|Amphibians|Reptiles|Mammals|Fish|Many amphibians begin life in water.
What is a female deer called?|Doe|Vixen|Sow|Mare|A male is often called a buck or stag.
Which animals use echolocation to navigate and hunt, alongside many bats?|Dolphins|Sea turtles|Kangaroos|Giraffes|Dolphins emit clicks and listen for echoes.
Which insect goes through a nymph stage rather than a pupa?|Grasshopper|Butterfly|Beetle|Housefly|Grasshoppers have incomplete metamorphosis.
What is a male pig kept for breeding called?|Boar|Sow|Ram|Gander|A female that has had piglets is a sow.
What is a young hare called?|Leveret|Kit|Joey|Fawn|Hares are born with fur and open eyes.
How many chambers does a mammal's heart have?|Four|Two|Three|Five|Two atria and two ventricles.
What is a male goose called?|Gander|Drake|Cob|Tom|A female is simply called a goose.
What name is given to animals that are mainly active at night?|Nocturnal|Diurnal|Crepuscular|Aquatic|Diurnal animals are active by day.
Which fish is noted for the male carrying the young in a pouch?|Seahorse|Clownfish|Salmon|Pufferfish|Females deposit eggs into the male's pouch.
What is the hard substance of a rhinoceros horn mainly made of?|Keratin|Bone|Ivory|Cartilage|Keratin also makes up hair and nails.
Which animal is the giraffe's closest living relative?|Okapi|Camel|Zebra|Llama|Both belong to the family Giraffidae.
# Animals:hard
Which order of mammals includes koalas and wombats?|Diprotodontia|Rodentia|Primates|Carnivora|The name refers to two forward-pointing lower teeth.
Which structure do sharks lack that helps many bony fish control buoyancy?|Swim bladder|Gills|Fins|Lateral line|Sharks rely partly on an oily liver.
Which order of mammals includes elephants?|Proboscidea|Sirenia|Perissodactyla|Hyracoidea|The name refers to the trunk.
Which phylum do insects, spiders and crustaceans belong to?|Arthropoda|Mollusca|Annelida|Cnidaria|Arthropods have jointed legs and exoskeletons.
What is the term for an animal that gives birth to live young?|Viviparous|Oviparous|Hermaphroditic|Parthenogenetic|Oviparous animals lay eggs.
Which organ in a snake's mouth helps it analyse scent particles from the tongue?|Jacobson's organ|Organ of Corti|Weberian apparatus|Malpighian tubule|It is also called the vomeronasal organ.
Which order of insects do dragonflies belong to?|Odonata|Orthoptera|Hemiptera|Neuroptera|Damselflies belong to it too.
What is the rasping feeding structure of many molluscs called?|Radula|Proboscis|Mandible|Chelicera|Snails scrape food with it.
To which class do the true jellyfish belong?|Scyphozoa|Anthozoa|Cephalopoda|Holothuroidea|Scyphozoans belong to the cnidarians.
What do paper wasps chiefly use to make their nests?|Chewed plant fibre|Beeswax|Silk|Pebbles|The fibre is mixed with saliva into a papery pulp.
Which mammals make up the group Xenarthra along with anteaters and sloths?|Armadillos|Pangolins|Aardvarks|Hedgehogs|Pangolins are not xenarthrans.
In birds, what is the muscular stomach that grinds food called?|Gizzard|Crop|Cloaca|Proventriculus|Many birds swallow grit to aid grinding.
Which term describes animals whose body temperature is largely set by their surroundings?|Ectothermic|Endothermic|Homeothermic|Estivating|Most reptiles are ectotherms.
What is the keeping of juvenile features into adulthood, as seen in the axolotl, called?|Neoteny|Mimicry|Autotomy|Diapause|Axolotls keep their gills as adults.
What is the deliberate shedding of a tail by a lizard called?|Autotomy|Ecdysis|Neoteny|Torpor|It can distract a predator.
Which echinoderm group includes sea cucumbers?|Holothuroidea|Asteroidea|Echinoidea|Crinoidea|Asteroidea are the starfish.
Which part of a spider produces its silk?|Spinnerets|Pedipalps|Chelicerae|Book lungs|Silk emerges from spinnerets near the rear.
What is the term for a harmless species evolving to resemble a harmful one?|Batesian mimicry|Müllerian mimicry|Camouflage|Symbiosis|Henry Walter Bates described it.
# Mythology:easy
In Greek mythology, who is the king of the gods?|Zeus|Ares|Hermes|Apollo|Zeus rules from Mount Olympus.
Which Greek hero is famous for twelve labours?|Heracles|Odysseus|Jason|Perseus|The Romans called him Hercules.
What is the name of the winged horse of Greek myth?|Pegasus|Cerberus|Chiron|Argus|Pegasus sprang from Medusa's blood.
Which creature has the head of a woman and the tail of a fish?|Mermaid|Centaur|Harpy|Griffin|Mermaids appear in many seafaring tales.
Who is the Greek goddess of love?|Aphrodite|Athena|Hera|Artemis|The Romans identified her with Venus.
Which monster has snakes for hair and turns people to stone?|Medusa|Scylla|Charybdis|Echidna|Perseus beheaded her.
What creature is half human and half horse?|Centaur|Satyr|Minotaur|Sphinx|Chiron is a famous centaur.
In Greek myth, who flew too close to the sun?|Icarus|Daedalus|Phaethon|Bellerophon|The wax on his wings melted.
Which bird is said to be reborn from its own ashes?|Phoenix|Roc|Griffin|Harpy|The phoenix symbolises renewal.
In Norse myth, who is the trickster god?|Loki|Baldr|Tyr|Heimdall|Loki often causes trouble for the gods.
Which box, or jar, released troubles into the world when opened?|Pandora's|Midas's|Medea's|Circe's|Hope remained inside.
Which king's touch turned everything to gold?|Midas|Minos|Priam|Creon|The gift soon became a curse.
Which wooden structure did the Greeks use to get soldiers inside Troy?|A horse|A ship|A tower|A bull|Soldiers hid inside the Trojan Horse.
Which three-headed dog guards the Greek underworld?|Cerberus|Orthrus|Argus|Laelaps|Heracles captured it in one labour.
Which Greek god is the messenger with winged sandals?|Hermes|Hephaestus|Dionysus|Hades|The Romans called him Mercury.
Who is the Roman god of war?|Mars|Neptune|Vulcan|Saturn|Mars corresponds broadly to the Greek Ares.
In Arthurian legend, what is the name of the king's sword?|Excalibur|Durandal|Gram|Joyeuse|It is often given by the Lady of the Lake.
# Mythology:medium
Who is the Greek goddess of wisdom and patron of Athens?|Athena|Demeter|Hestia|Persephone|She sprang from the head of Zeus.
Who is the chief god of the Norse pantheon?|Odin|Freyr|Njord|Bragi|Odin gave an eye for wisdom.
Which Egyptian god is the ruler of the underworld and judge of the dead?|Osiris|Ra|Horus|Set|Osiris was killed by Set and restored by Isis.
Which hero led the Argonauts in search of the Golden Fleece?|Jason|Theseus|Achilles|Orpheus|Medea helped him obtain it.
What was the only vulnerable part of Achilles in the popular legend?|His heel|His eye|His neck|His shoulder|His mother held him there while dipping him.
Which Greek musician tried to lead Eurydice back from the underworld?|Orpheus|Amphion|Arion|Linus|He lost her by looking back.
In Norse myth, what is the hall of slain warriors called?|Valhalla|Niflheim|Jotunheim|Vanaheim|Valkyries bring warriors there.
Which Greek titan stole fire for humanity?|Prometheus|Atlas|Cronus|Epimetheus|Zeus punished him severely.
Which Egyptian god is often shown with a falcon head and is son of Isis?|Horus|Thoth|Sobek|Khnum|Horus fought Set for the throne.
Who is the Greek god of wine?|Dionysus|Pan|Morpheus|Aeolus|The Romans knew him as Bacchus.
Which creature posed a riddle to Oedipus?|The Sphinx|The Chimera|The Hydra|The Siren|Oedipus answered that it was man.
Which many-headed serpent did Heracles kill at Lerna?|The Hydra|The Python|The Basilisk|Ladon|Cut heads grew back until cauterised.
Who is the Roman equivalent of the Greek goddess Hera?|Juno|Minerva|Diana|Ceres|Juno was queen of the Roman gods.
In Norse myth, what is the rainbow bridge to Asgard called?|Bifröst|Gjallarbrú|Yggdrasil|Gleipnir|Heimdall watches over it.
Which Greek youth fell in love with his own reflection?|Narcissus|Adonis|Hyacinthus|Endymion|A flower bears his name.
Which wife in the Odyssey delayed her suitors by unravelling a shroud each night?|Penelope|Andromache|Helen|Clytemnestra|She waited for Odysseus to return.
Which Mesopotamian hero is the subject of an ancient epic about a search for immortality?|Gilgamesh|Sargon|Hammurabi|Nimrod|Enkidu is his close companion.
# Mythology:hard
In Norse myth, which wolf is prophesied to kill Odin at Ragnarök?|Fenrir|Sköll|Hati|Garm|Víðarr avenges Odin.
Who was the mother of the Greek muses?|Mnemosyne|Themis|Leto|Rhea|Mnemosyne personified memory.
Which Egyptian god of writing is often shown with the head of an ibis?|Thoth|Ptah|Khepri|Montu|Thoth also appears as a baboon.
Which of the Greek Fates was said to cut the thread of life?|Atropos|Clotho|Lachesis|Nemesis|Clotho spins and Lachesis measures.
What is the name of the thin dwarf-made fetter forged to bind the great wolf of Norse myth?|Gleipnir|Gjallarhorn|Draupnir|Mjolnir|It looked as slight as a ribbon.
Which river of the Greek underworld caused forgetfulness?|Lethe|Styx|Acheron|Phlegethon|The dead drank from it.
In Norse myth, which squirrel carries messages up and down the world tree?|Ratatoskr|Níðhöggr|Huginn|Sleipnir|It relays insults between eagle and serpent.
What is the name of Odin's eight-legged horse?|Sleipnir|Gullinbursti|Hófvarpnir|Skinfaxi|Loki was its mother.
Which Mesoamerican deity's name means feathered serpent?|Quetzalcoatl|Tlaloc|Huitzilopochtli|Tezcatlipoca|He was important in Aztec religion.
In Hindu mythology, what is the name of the bird-like mount of Vishnu?|Garuda|Nandi|Airavata|Hamsa|Garuda is an enemy of serpents.
Which Greek primordial goddess personified the night?|Nyx|Hemera|Eos|Selene|Hesiod makes her a child of Chaos.
Which Japanese sun goddess hid in a cave and darkened the world?|Amaterasu|Izanami|Benzaiten|Uzume|She was coaxed out by the other gods.
In Egyptian belief, against what was the heart of the dead weighed?|A feather|A scarab|A gold disc|A lotus|The feather represented Maat.
In Egyptian myth, which lioness-headed goddess did Ra send to punish humanity?|Sekhmet|Isis|Nephthys|Nut|She was stopped by being tricked into drinking red beer.
In Norse cosmology, what is the realm of fire called?|Muspelheim|Niflheim|Alfheim|Midgard|Surtr is associated with it.
Which Babylonian god defeated the sea monster Tiamat?|Marduk|Enlil|Shamash|Nergal|The story appears in the Enuma Elish.
In Irish myth, which hero is known as the Hound of Ulster?|Cú Chulainn|Fionn mac Cumhaill|Oisín|Lugh|He defends Ulster in the Táin.
Which Greek nymph was cursed to repeat only the words of others?|Echo|Daphne|Calypso|Arethusa|Her story is linked with Narcissus.
# Society:easy
What is the set of fundamental rules by which a country is governed often called?|A constitution|A census|A tariff|A budget|It sets out powers and limits.
What do people cast to choose a representative in an election?|A vote|A tax|A visa|A lease|Voting selects candidates.
Which official document is usually needed to travel to another country?|A passport|A receipt|A library card|A diploma|It proves identity and nationality.
What is money paid to the government from income or purchases called?|Tax|Rent|Interest|Dividend|Taxes fund public services.
Who is in charge of a trial in a court of law and passes sentence?|A judge|A mayor|A notary|An auditor|The judge applies the law.
What is a group of citizens who decide the facts in some trials called?|A jury|A cabinet|A committee|A senate|Jurors give a verdict.
What is the elected head of a town or city council often called?|Mayor|Ambassador|Chancellor|Governor-General|Mayors lead many local governments.
Which emergency service uses engines carrying hoses and ladders?|Fire service|Police|Ambulance service|Coastguard|Firefighters also carry out rescues.
What is a place where books are lent to the public called?|Library|Museum|Gallery|Archive|Public libraries lend freely to members.
What is the money a worker is paid for their job called?|Wages|Taxes|Fines|Premiums|Wages or salary pay for work.
What is a person who buys goods or services for their own use called?|Consumer|Producer|Wholesaler|Regulator|Consumers are the end users.
In which body do a country's elected lawmakers usually sit?|Parliament|Judiciary|Civil service|Central bank|Parliaments debate and pass laws.
What is an organised refusal by employees to work, to press demands, called?|A strike|A merger|A levy|An audit|Trade unions may call strikes.
What is the paper on which a voter secretly marks a choice called?|Ballot|Writ|Charter|Invoice|A secret ballot protects voters.
What is a person who has fled their country to escape persecution called?|Refugee|Tourist|Diplomat|Commuter|Refugees have protection under international law.
What do we call money set aside and not spent?|Savings|Debt|Expenses|Overdraft|Savings can earn interest.
Which national symbol is a piece of cloth flown from a pole?|Flag|Anthem|Motto|Currency|National flags are widely recognised emblems.
# Society:medium
What is the term for government by the people, usually through elections?|Democracy|Oligarchy|Theocracy|Autocracy|The word comes from Greek for people and rule.
What is a system of government headed by a hereditary ruler?|Monarchy|Republic|Federation|Anarchy|A monarch may be constitutional or absolute.
What is a general official pardon for a group of offenders called?|Amnesty|Quarantine|Embargo|Census|It is often used for political offences.
Which body of the United Nations has five permanent members with veto power?|Security Council|General Assembly|Economic and Social Council|Secretariat|The five can block substantive resolutions.
What is the term for taxes charged on imported goods?|Tariffs|Subsidies|Excise rebates|Dividends|Tariffs raise the price of imports.
What is the division of government into legislature, executive and judiciary called?|Separation of powers|Devolution|Federalism|Rule by decree|Each branch checks the others.
What is the study of human societies and social behaviour called?|Sociology|Geology|Philology|Cartography|Sociologists study institutions and groups.
What is the temporary release of an accused person awaiting trial, often against security, called?|Bail|Parole|Probation|Remand|Conditions are often attached.
What is the term for a formal agreement between states?|Treaty|Statute|Bylaw|Writ|Treaties bind the parties under international law.
Which international court in The Hague settles disputes between states?|International Court of Justice|European Court of Human Rights|International Criminal Court|Court of Arbitration for Sport|It is a principal organ of the UN.
What is the formal handing over of a suspect to another country's justice system called?|Extradition|Deportation|Naturalisation|Annexation|It is usually governed by treaty.
What is a party's published statement of policies before an election?|Manifesto|Writ|Affidavit|Communiqué|Voters can compare manifestos.
What is the right of adults to vote called?|Suffrage|Sovereignty|Tenure|Franchise tax|Universal suffrage extends it to all adults.
What is the institution that sets a country's monetary policy usually called?|Central bank|Stock exchange|Credit union|Customs service|It often sets a key interest rate.
What is the term for government in which power is shared between national and regional levels?|Federalism|Unitarism|Autarky|Plutocracy|Federations include Germany and Canada.
What is a written statement made under oath called?|Affidavit|Subpoena|Indictment|Injunction|False statements in it can be perjury.
What is the term for lying under oath in court?|Perjury|Libel|Fraud|Contempt|Perjury is a criminal offence.
# Society:hard
Which sociologist wrote The Protestant Ethic and the Spirit of Capitalism?|Max Weber|Émile Durkheim|Karl Marx|Georg Simmel|Weber linked religious ideas to economic conduct.
Which thinker's Leviathan argued for a strong sovereign to avoid a state of war?|Thomas Hobbes|John Locke|Jean-Jacques Rousseau|David Hume|It was published in 1651.
Which French sociologist wrote a study titled Suicide in 1897?|Émile Durkheim|Auguste Comte|Marcel Mauss|Gabriel Tarde|He related rates to social integration.
What is the legal principle that courts follow earlier decisions called?|Stare decisis|Habeas corpus|Res ipsa loquitur|Mens rea|It underpins common-law precedent.
Which writ protects against unlawful detention?|Habeas corpus|Mandamus|Certiorari|Quo warranto|It requires a detainee to be brought before a court.
What term describes the guilty mind required for many crimes?|Mens rea|Actus reus|Prima facie|Ultra vires|Actus reus is the guilty act.
What is rule by a small group of people called?|Oligarchy|Ochlocracy|Gerontocracy|Theocracy|Power sits with a few.
Which electoral method awards seats in line with each party's share of votes?|Proportional representation|First past the post|Alternative vote|Two-round system|It tends to produce coalitions.
What is the manipulation of electoral district boundaries for advantage called?|Gerrymandering|Filibustering|Logrolling|Lobbying|The term dates from early nineteenth-century America.
Which German sociologist distinguished Gemeinschaft from Gesellschaft?|Ferdinand Tönnies|Georg Simmel|Werner Sombart|Robert Michels|The terms are often translated as community and society.
Which sociologist wrote The Presentation of Self in Everyday Life?|Erving Goffman|Harold Garfinkel|George Herbert Mead|Howard Becker|It compares social life to theatre.
Which term describes tactics of prolonged speaking to delay a vote?|Filibuster|Gerrymander|Cloture|Quorum|Cloture is used to end it.
What is the minimum number of members needed for a meeting to act?|Quorum|Plurality|Majority leader|Mandate|Rules set it for each body.
What is the term for the tendency of public goods to be used without paying?|Free-rider problem|Moral hazard|Adverse selection|Tragedy of the commons|Non-excludable goods invite it.
Which American sociologist coined the phrase 'self-fulfilling prophecy'?|Robert K. Merton|Talcott Parsons|C. Wright Mills|Herbert Blumer|Merton described it in 1948.
What is the term for acting beyond one's legal powers?|Ultra vires|Sub judice|Pro bono|In camera|Such acts can be set aside.
Which concept names a state's exclusive authority over its territory?|Sovereignty|Suzerainty|Hegemony|Autarky|Suzerainty is control over a dependent state's foreign affairs.
Which theorem by Kenneth Arrow concerns the limits of ranked voting systems?|Impossibility theorem|Median voter theorem|Coase theorem|Jury theorem|No ranked system meets all of his fairness conditions.
# Space & Astronomy:easy
What is the star at the centre of our solar system?|The Sun|Polaris|Sirius|Vega|The planets orbit it.
Which body has the greatest effect on Earth's ocean tides?|The Moon|The Sun|Jupiter|Venus|The Sun has a smaller effect.
Which planet is known as the Red Planet?|Mars|Venus|Jupiter|Saturn|Iron oxide gives it its colour.
Which galaxy contains our solar system?|The Milky Way|Andromeda|Triangulum|Whirlpool|We see its disc as a band across the sky.
What is a person trained to travel in space called?|Astronaut|Astronomer|Aviator|Astrologer|Russian spacefarers are called cosmonauts.
What is the bowl-shaped hollow left by a space rock's impact called?|Crater|Canyon|Geyser|Delta|The Moon's surface has many of them.
What is a rock that burns up brightly in the atmosphere commonly called?|Shooting star|Comet|Nebula|Quasar|The streak is a meteor.
Which instrument is used to view distant stars?|Telescope|Microscope|Periscope|Stethoscope|Telescopes gather and magnify light.
What force keeps planets in orbit around the Sun?|Gravity|Magnetism|Friction|Air pressure|Gravity pulls them towards the Sun.
Which planet is the farthest from the Sun?|Neptune|Uranus|Saturn|Mars|Pluto is classed as a dwarf planet.
What is a group of stars forming a recognised pattern called?|Constellation|Galaxy|Nebula|Cluster of moons|Orion is a well-known example.
How long does Earth take to orbit the Sun?|About one year|About one day|About one month|About ten years|The orbit takes roughly 365.25 days.
What causes day and night on Earth?|Earth's rotation|Earth's orbit of the Sun|The Moon's orbit|The Sun's spin|Earth turns once about every day.
Which planet is second from the Sun?|Venus|Mars|Neptune|Saturn|Venus is often bright in the evening sky.
What is the icy body that grows a tail when near the Sun?|Comet|Asteroid|Meteorite|Moon|Heating releases gas and dust.
What is a space rock that reaches the ground called?|Meteorite|Meteor|Comet|Asteroid belt|A meteor is the streak of light.
What is an object placed in orbit around a planet to relay signals called?|Satellite|Telescope|Asteroid|Nebula|Communications satellites link distant places.
# Space & Astronomy:medium
Who was the second person to walk on the Moon?|Buzz Aldrin|Michael Collins|Pete Conrad|Alan Bean|He followed Neil Armstrong on Apollo 11.
Between which two planets does the main asteroid belt lie?|Mars and Jupiter|Earth and Mars|Jupiter and Saturn|Venus and Earth|Ceres is its largest body.
Which galaxy is the nearest large neighbour of the Milky Way?|Andromeda|Sombrero|Whirlpool|Pinwheel|Andromeda is also called M31.
What is the stream of charged particles flowing out from the Sun called?|Solar wind|Cosmic dust|Zodiacal light|Sunspots|It helps to shape comet tails.
Which planet rotates on its side with a very large axial tilt?|Uranus|Jupiter|Venus|Mars|Its tilt is about 98 degrees.
What is the largest planet's largest moon?|Ganymede|Callisto|Io|Europa|Ganymede orbits Jupiter.
Which phenomenon occurs when the Moon blocks the Sun from view?|Solar eclipse|Lunar eclipse|Equinox|Transit of Venus|It can only happen at new moon.
What is an exploding star called?|Supernova|Pulsar|Red dwarf|Nebula|Supernovae can briefly outshine a galaxy.
Which telescope was launched into low Earth orbit in 1990?|Hubble|Kepler|Spitzer|Chandra|The Space Shuttle deployed it.
What is the brightest star in the night sky?|Sirius|Polaris|Betelgeuse|Vega|Sirius is in Canis Major.
Which probe carried a golden record into interstellar space along with its twin?|Voyager 1|Cassini|Galileo|New Horizons|Both Voyagers carry records.
What is a cloud of gas and dust where stars can form called?|Nebula|Corona|Magnetosphere|Heliopause|The Orion Nebula is an example.
What is the outermost part of the Sun's atmosphere called?|Corona|Photosphere|Chromosphere|Core|It is visible during a total eclipse.
Which planet takes longer to rotate once on its axis than to orbit the Sun?|Venus|Mercury|Mars|Neptune|Venus rotates very slowly.
What is the main element fused in the Sun's core?|Hydrogen|Helium|Carbon|Iron|Fusion turns hydrogen into helium.
Which dwarf planet did New Horizons fly past in 2015?|Pluto|Ceres|Eris|Haumea|It returned detailed images.
What is the point in an orbit around Earth closest to Earth?|Perigee|Apogee|Aphelion|Zenith|Apogee is the farthest point.
# Space & Astronomy:hard
What is the boundary layer of the Sun that we see as its visible surface?|Photosphere|Corona|Chromosphere|Convective zone|Most visible sunlight comes from it.
Who formulated three laws of planetary motion from Tycho Brahe's data?|Johannes Kepler|Galileo Galilei|Isaac Newton|Nicolaus Copernicus|Kepler found that orbits are ellipses.
What is a rapidly rotating neutron star that emits beams of radiation called?|Pulsar|Quasar|White dwarf|Protostar|Its beams appear as regular pulses.
Which spacecraft made the first close flyby of Neptune?|Voyager 2|Voyager 1|Pioneer 11|New Horizons|The flyby took place in 1989.
Which astronomer's galaxy rotation studies gave strong evidence for dark matter?|Vera Rubin|Henrietta Leavitt|Edwin Hubble|Caroline Herschel|Outer stars orbit faster than visible mass explains.
Which variable stars did Henrietta Leavitt link with a period-luminosity relation?|Cepheids|Pulsars|Novae|Mira variables|This gave a way to measure distances.
What is the disc-shaped region of icy bodies just beyond Neptune called?|Kuiper belt|Asteroid belt|Van Allen belt|Roche lobe|Pluto is one of its members.
What is the radiation left over from the early universe called?|Cosmic microwave background|Hawking radiation|Solar wind|Synchrotron glow|It was detected by Penzias and Wilson.
Which point in a solar orbit is closest to the Sun?|Perihelion|Aphelion|Perigee|Apoapsis|Earth reaches it in early January.
Which diagram plots stars' luminosity against temperature or spectral class?|Hertzsprung-Russell diagram|Hubble tuning fork|Feynman diagram|Minkowski diagram|Most stars lie on its main sequence.
Who discovered the planet Uranus in 1781?|William Herschel|Charles Messier|Johann Galle|Giovanni Cassini|Herschel first thought it might be a comet.
Which largest moon of Neptune orbits backwards relative to the planet's spin?|Triton|Nereid|Proteus|Charon|Triton may be a captured body.
What is the name of the distance within which tidal forces can break up a moon?|Roche limit|Schwarzschild radius|Hill sphere|Chandrasekhar limit|Rings may form inside it.
What is the radius of a non-rotating black hole's event horizon called?|Schwarzschild radius|Roche limit|Bohr radius|Jeans length|It is proportional to mass.
Besides hydrogen, which element did the Big Bang produce in the largest amount?|Helium|Carbon|Oxygen|Iron|Big Bang nucleosynthesis made mainly hydrogen and helium.
Which catalogue of fuzzy objects did a French comet hunter compile?|Messier catalogue|New General Catalogue|Henry Draper Catalogue|Hipparcos Catalogue|Charles Messier listed objects such as M31.
What is the term for the Sun's apparent yearly path across the sky?|Ecliptic|Meridian|Celestial equator|Horizon|The zodiac constellations lie along it.
Which Lagrange point lies between Earth and the Sun?|L1|L2|L4|L5|Solar observatories are stationed there.
# Engineering:easy
Which tool is used to drive nails into wood?|Hammer|Screwdriver|Spanner|Chisel|A hammer delivers a striking force.
Which tool with fixed or adjustable jaws is used to tighten nuts and bolts?|Spanner|Chisel|Mallet|Plane|It is also called a wrench.
Which tool with a flat blade is pushed into the ground with a foot to dig soil?|Spade|Rake|Shears|Broom|Its blade is usually flat or slightly curved.
What barrier holds back water to form a reservoir?|Dam|Pier|Arch|Kerb|Dams can also generate electricity.
Which simple machine uses a grooved wheel and a rope to lift loads?|Pulley|Wedge|Inclined plane|Lever|Pulleys can change the direction of a force.
What is a sloping surface used to raise loads called?|Ramp|Axle|Spring|Valve|It is also called an inclined plane.
What circular part turns on an axle to move a vehicle?|Wheel|Piston|Rotor blade|Gasket|Wheels and axles reduce friction.
Which device stores electrical energy chemically to power a torch?|Battery|Fuse|Switch|Resistor|Cells convert chemical energy to electricity.
What opens and closes an electric circuit?|Switch|Bulb|Wire|Socket cover|A closed switch lets current flow.
Which tool is used to cut wood with a toothed blade?|Saw|File|Drill|Clamp|The teeth remove material.
Which machine lifts heavy loads on building sites using a long arm?|Crane|Lathe|Turbine|Pump|Cranes move materials to height.
What instrument is commonly used to measure length?|Ruler|Thermometer|Balance|Stopwatch|Rulers are marked in units of length.
What is a passage dug through a hill for a road or railway?|Tunnel|Viaduct|Causeway|Embankment|Tunnels pass beneath obstacles.
Which part of a car is pressed to slow it down?|Brake pedal|Accelerator|Clutch|Horn|Brakes convert motion into heat.
What device moves water or other fluids through pipes?|Pump|Gear|Hinge|Beam|Pumps raise pressure.
What joint lets a door swing open and closed?|Hinge|Rivet|Weld|Dowel|A hinge allows rotation about one axis.
Which tool uses a bubble to check that a surface is horizontal?|Spirit level|Tape measure|Set square|Plumb bob|The bubble settles between two marks when level.
# Engineering:medium
Which metal is the main component of steel?|Iron|Aluminium|Copper|Zinc|Steel is iron alloyed with carbon.
Which alloy is made mainly of copper and tin?|Bronze|Brass|Solder|Pewter|Brass is copper with zinc.
What device protects a circuit by melting when current is too high?|Fuse|Capacitor|Relay|Diode|The melted element breaks the circuit.
Which component stores energy in an electric field?|Capacitor|Inductor|Resistor|Transistor|Its plates hold opposite charges.
Which semiconductor device can amplify or switch signals?|Transistor|Fuse|Transformer|Potentiometer|Transistors underpin modern electronics.
What type of force is a cable in a suspension bridge mainly under?|Tension|Compression|Torsion|Buckling|Cables can only carry pull.
What rotating machine extracts energy from moving fluid?|Turbine|Compressor|Solenoid|Carburettor|Turbines drive generators.
What converts mechanical energy into electrical energy?|Generator|Motor|Rectifier|Heater|A motor does the reverse.
Which device converts alternating current into direct current?|Rectifier|Inverter|Transformer|Oscillator|An inverter does the reverse.
What is the process of shaping metal by forcing it through a die opening called?|Extrusion|Casting|Forging|Sintering|Aluminium window frames are made this way.
Which property describes a material returning to shape after loading?|Elasticity|Plasticity|Ductility|Brittleness|Plastic deformation is permanent.
What process joins metals by melting them together?|Welding|Riveting|Bolting|Gluing|The joint fuses the parent metal.
Which curved structure carries loads mainly in compression?|Arch|Cable|Membrane|Tie rod|Masonry arches exploit stone's compressive strength.
What is a material that can be drawn into wire described as?|Ductile|Brittle|Porous|Opaque|Copper is notably ductile.
Which engine cycle is used by typical petrol engines?|Otto cycle|Diesel cycle|Rankine cycle|Brayton cycle|Ignition is by spark.
Which component reduces friction between a rotating shaft and its support?|Bearing|Gasket|Spring|Coupling|Balls or rollers are often used inside it.
What is the process of coating steel with zinc to resist corrosion called?|Galvanising|Anodising|Annealing|Tempering|Zinc corrodes in preference to steel.
# Engineering:hard
What is the ratio of stress to strain in the elastic region called?|Young's modulus|Poisson's ratio|Yield strength|Toughness|It measures stiffness.
What is the local rise in stress around a hole or notch called?|Stress concentration|Strain hardening|Thermal expansion|Elastic recovery|Rounded corners reduce it.
What is failure under repeated cyclic loading called?|Fatigue|Creep|Buckling|Yielding|Cracks grow over many cycles.
What is slow permanent deformation under sustained load called?|Creep|Fatigue|Spalling|Resonance|It matters at high temperatures.
What is the sideways collapse of a slender column in compression called?|Buckling|Shearing|Creep|Necking|Euler analysed the critical load.
Which heat treatment softens metal by heating and slow cooling?|Annealing|Quenching|Tempering|Case hardening|It relieves internal stresses.
What cycle underlies steam power stations?|Rankine cycle|Otto cycle|Stirling cycle|Diesel cycle|Water is pumped, boiled, expanded and condensed.
What is the term for vapour bubbles forming and collapsing in a pump?|Cavitation|Water hammer|Turbulence|Surge|Collapse can pit impeller surfaces.
Which principle relates a fluid's speed rise to a pressure fall in steady flow?|Bernoulli's principle|Archimedes' principle|Le Chatelier's principle|Saint-Venant's principle|It applies along a streamline.
What type of bridge has beams anchored at one end projecting outwards?|Cantilever|Bowstring|Pontoon|Cable-stayed|The Forth Bridge uses this principle.
Which common feedback controller acts on present, accumulated and predicted error?|PID controller|PLC ladder|Bang-bang controller|Kalman filter|It is widely used in process control.
Which law says the charge flowing into a circuit junction each second equals the charge flowing out?|Kirchhoff's current law|Faraday's law|Lenz's law|Thevenin's theorem|It follows from charge conservation.
What is the name for large vibration when forcing matches natural frequency?|Resonance|Damping|Fatigue|Hysteresis|Damping limits the amplitude.
What property is the ability to absorb energy before fracturing?|Toughness|Hardness|Stiffness|Conductivity|Tough materials resist cracking under impact.
Which iron-carbon phase is obtained by rapidly quenching austenite?|Martensite|Ferrite|Cementite|Pearlite|It is very hard and brittle.
What is the axis of a bent beam where longitudinal strain is zero?|Neutral axis|Principal axis|Centre of pressure|Shear plane|Fibres on either side stretch or compress.
What is the name for the highest stress on an engineering stress-strain curve?|Ultimate tensile strength|Yield strength|Shear strength|Fatigue limit|Ductile specimens begin to neck there.
What is the lateral contraction to axial extension ratio called?|Poisson's ratio|Young's modulus|Bulk modulus|Aspect ratio|It is about 0.3 for many metals.
"""
