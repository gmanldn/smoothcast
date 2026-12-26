"""Top-ups taking the older offline topics to at least twenty questions per level (#9862). Data only.

One question per line: ``prompt|answer|wrong|wrong|wrong``, with an optional explanation as a sixth field,
in blocks headed ``# Category:level``. The seven topics that must explain are in ``superquiz_older_pinned``.
"""
from __future__ import annotations

import superquiz_older_pinned


def parse(block: str) -> list[dict[str, object]]:
    """The playable questions in a block of authored lines."""
    questions: list[dict[str, object]] = []
    category = difficulty = ""
    for line in block.splitlines():
        line = line.strip()
        if line.startswith("#"):
            category, _, difficulty = line[1:].strip().partition(":")
        elif line:
            prompt, answer, first, second, third, *explanation = line.split("|")
            question: dict[str, object] = {"question": prompt, "answer": answer,
                                           "incorrect_answers": [first, second, third],
                                           "category": category, "difficulty": difficulty}
            if explanation:
                question["explanation"] = explanation[0]
            questions.append(question)
    return questions


_DATA = """
# Geography:easy
What is the capital of Italy?|Rome|Milan|Venice|Naples
What is the capital of Spain?|Madrid|Barcelona|Seville|Valencia
Which country is shaped like a boot?|Italy|Greece|Portugal|Croatia
On which continent is Egypt mainly located?|Africa|Asia|Europe|Oceania
What is the capital of Japan?|Tokyo|Osaka|Kyoto|Nagoya
Which ocean lies between Europe and North America?|Atlantic Ocean|Indian Ocean|Pacific Ocean|Southern Ocean
What is the capital of England?|London|Manchester|Birmingham|Liverpool
Which country is home to the Taj Mahal?|India|Iran|Pakistan|Turkey
Which is the coldest continent?|Antarctica|Europe|Asia|North America
What is the capital of Germany?|Berlin|Munich|Hamburg|Frankfurt
Which country has a maple leaf on its flag?|Canada|Austria|Switzerland|Denmark
In which country would you find the pyramids of Giza?|Egypt|Sudan|Mexico|Jordan
# Geography:hard
What is the capital of Mongolia?|Ulaanbaatar|Astana|Bishkek|Tashkent
Which river flows through Baghdad?|Tigris|Euphrates|Jordan|Karun
Which country completely surrounds Lesotho?|South Africa|Botswana|Mozambique|Namibia
What is the highest mountain in Africa?|Kilimanjaro|Mount Kenya|Mount Stanley|Ras Dashen
Which strait separates Alaska from Russia?|Bering Strait|Davis Strait|Cook Strait|Denmark Strait
What is the capital of Bhutan?|Thimphu|Kathmandu|Dhaka|Gangtok
Which desert covers much of Botswana?|Kalahari|Namib|Gobi|Thar
Which sea is bordered by both Kazakhstan and Iran?|Caspian Sea|Black Sea|Aral Sea|Red Sea
# Literature:easy
Who wrote Hamlet?|William Shakespeare|Christopher Marlowe|Ben Jonson|John Milton
Who wrote A Christmas Carol?|Charles Dickens|Thomas Hardy|Anthony Trollope|Wilkie Collins
Who wrote Alice's Adventures in Wonderland?|Lewis Carroll|Edward Lear|J. M. Barrie|Kenneth Grahame
Who wrote Charlie and the Chocolate Factory?|Roald Dahl|C. S. Lewis|A. A. Milne|Enid Blyton
Which boy in a J. M. Barrie story never grows up?|Peter Pan|Tom Sawyer|Oliver Twist|Christopher Robin
Who wrote the Harry Potter novels?|J. K. Rowling|Philip Pullman|Jacqueline Wilson|Terry Pratchett
Which bear created by A. A. Milne loves honey?|Winnie-the-Pooh|Paddington|Baloo|Rupert
Who wrote Treasure Island?|Robert Louis Stevenson|Rudyard Kipling|Daniel Defoe|Jonathan Swift
In which tale does a girl lose a glass slipper?|Cinderella|Snow White|Rapunzel|Sleeping Beauty
Which wooden puppet's nose grows when he lies?|Pinocchio|Geppetto|Petrushka|Punch
Who wrote The Jungle Book?|Rudyard Kipling|H. Rider Haggard|Jack London|Arthur Ransome
In the first published Narnia story, what does Lucy walk through to reach the magical land?|A wardrobe|A mirror|A chimney|A painting
Who wrote the Famous Five adventures?|Enid Blyton|Beatrix Potter|E. Nesbit|Noel Streatfeild
Which rabbit did Beatrix Potter write about getting into Mr. McGregor's garden?|Peter Rabbit|Br'er Rabbit|Thumper|The March Hare
What do we call a long fictional story published as a book?|Novel|Sonnet|Limerick|Haiku
Which outlaw of Sherwood Forest robs the rich to give to the poor?|Robin Hood|Dick Turpin|William Tell|Rob Roy
Who wrote the story The Ugly Duckling?|Hans Christian Andersen|Charles Perrault|Jacob Grimm|Aesop
What kind of book lists words and their meanings?|Dictionary|Atlas|Almanac|Anthology
# Literature:hard
Which novel opens with the sentence 'All happy families are alike'?|Anna Karenina|War and Peace|Fathers and Sons|Madame Bovary
Who wrote the novel Tristram Shandy?|Laurence Sterne|Henry Fielding|Samuel Richardson|Tobias Smollett
Who wrote The Magic Mountain?|Thomas Mann|Hermann Hesse|Franz Kafka|Robert Musil
Who wrote the poem The Rime of the Ancient Mariner?|Samuel Taylor Coleridge|William Wordsworth|Lord Byron|John Keats
Who wrote the novel Beloved?|Toni Morrison|Alice Walker|Maya Angelou|Zora Neale Hurston
Which Spanish author wrote Don Quixote?|Miguel de Cervantes|Lope de Vega|Pedro Calderón de la Barca|Francisco de Quevedo
Who wrote the Russian verse novel Eugene Onegin?|Alexander Pushkin|Mikhail Lermontov|Nikolai Gogol|Ivan Turgenev
What is a fourteen-line poem with a formal rhyme scheme called?|Sonnet|Villanelle|Sestina|Ode
Who wrote the novel Invisible Man, published in 1952?|Ralph Ellison|Richard Wright|James Baldwin|Langston Hughes
# Science:hard
Which particle was detected at CERN and announced in 2012?|Higgs boson|Top quark|Tau neutrino|W boson
What is the most abundant element by mass in Earth's crust?|Oxygen|Aluminium|Iron|Calcium
Which law says gas volume is inversely proportional to pressure at constant temperature?|Boyle's law|Charles's law|Avogadro's law|Dalton's law
Which part of the neuron typically carries signals away from the cell body?|Axon|Dendrite|Synaptic cleft|Nucleolus
Which base pairs with adenine in RNA?|Uracil|Thymine|Guanine|Cytosine
# History:easy
Which ancient people built the Colosseum?|Romans|Greeks|Persians|Phoenicians
Which material gave its name to the age between the Stone Age and the Iron Age?|Bronze|Copper|Gold|Lead
In which country did the Olympic Games begin in ancient times?|Greece|Italy|Egypt|Turkey
Which seafaring people from Scandinavia raided in longships?|Vikings|Saxons|Huns|Moors
Which wall did the Romans build across northern England?|Hadrian's Wall|Antonine Wall|Offa's Dyke|The Great Wall
Who sailed across the Atlantic in 1492 under the Spanish crown?|Christopher Columbus|Vasco da Gama|Ferdinand Magellan|John Cabot
Which Egyptian king's tomb was found by Howard Carter in 1922?|Tutankhamun|Ramesses II|Akhenaten|Khufu
Which French queen is associated with the phrase 'Let them eat cake'?|Marie Antoinette|Catherine de' Medici|Anne of Austria|Joséphine
What was the name of the ship that carried the Pilgrims to America in 1620?|Mayflower|Santa Maria|Endeavour|Golden Hind
Which city was divided by a famous wall during the Cold War?|Berlin|Vienna|Warsaw|Prague
Which leader is known for nonviolent resistance in India's independence movement?|Mahatma Gandhi|Jawaharlal Nehru|Subhas Chandra Bose|Muhammad Ali Jinnah
# History:medium
Who was the British prime minister for most of the Second World War?|Winston Churchill|Neville Chamberlain|Clement Attlee|Anthony Eden
In which year did the Second World War begin in Europe?|1939|1914|1936|1941
Which South African leader became president in 1994 after years in prison?|Nelson Mandela|F. W. de Klerk|Thabo Mbeki|Desmond Tutu
# History:hard
Which 1453 battle saw French artillery defeat John Talbot's army?|Castillon|Agincourt|Crécy|Poitiers
Who was the first emperor to unify China, in 221 BC?|Qin Shi Huang|Han Wudi|Kublai Khan|Sui Wendi
Which city did the Ottomans capture in 1453?|Constantinople|Belgrade|Vienna|Rhodes
In which year did the First Council of Nicaea meet?|325|381|431|451
Who was the Carthaginian general who crossed the Alps with elephants?|Hannibal|Hamilcar|Hasdrubal|Hanno
Which pharaoh-queen of the 18th dynasty built a temple at Deir el-Bahari?|Hatshepsut|Nefertiti|Cleopatra|Nefertari
Which 1066 battle saw Harold Godwinson defeat Harald Hardrada?|Stamford Bridge|Hastings|Fulford|Maldon
Which empire was led by Atahualpa when Pizarro arrived?|Inca Empire|Aztec Empire|Maya city states|Muisca Confederation
# Art:easy
Which colour do you get by mixing blue and yellow paint?|Green|Purple|Orange|Brown
What do you call a picture a person paints of themselves?|Self-portrait|Still life|Landscape|Mural
Which tool does a painter commonly use to apply paint?|Brush|Chisel|Lathe|Loom
What is a painting of countryside scenery called?|Landscape|Portrait|Still life|Collage
What is a painting of fruit and objects arranged on a table called?|Still life|Seascape|Fresco|Caricature
Which colour do you get by mixing red and yellow paint?|Orange|Green|Purple|Grey
What is art made by sticking pieces of paper and materials onto a surface?|Collage|Etching|Engraving|Fresco
What is a three-dimensional work carved or modelled by an artist?|Sculpture|Sketch|Print|Poster
Which colour results from mixing red and blue paint?|Purple|Green|Orange|Yellow
What is a quick, rough drawing called?|Sketch|Mosaic|Tapestry|Altarpiece
What is a painting made directly on a large wall called?|Mural|Miniature|Cameo|Icon
Which place displays paintings for the public to view?|Art gallery|Aquarium|Observatory|Library stacks
What is a picture made from small pieces of glass or stone?|Mosaic|Watercolour|Silhouette|Lithograph
What is a drawing that exaggerates a person's features for humour?|Caricature|Blueprint|Fresco|Still life
What is the stand that holds a painter's canvas called?|Easel|Palette|Frame|Plinth
Which Spanish artist co-founded Cubism?|Pablo Picasso|Joan Miró|Francisco Goya|El Greco
Which Dutch painter is known for cutting off part of his own ear?|Vincent van Gogh|Rembrandt|Piet Mondrian|Frans Hals
What is the board on which a painter mixes colours called?|Palette|Easel|Canvas|Frame
# Art:medium
Which artist is famous for Campbell's Soup Cans?|Andy Warhol|Roy Lichtenstein|Jasper Johns|Keith Haring
Which Mexican painter is renowned for her self-portraits?|Frida Kahlo|Leonora Carrington|Georgia O'Keeffe|Tamara de Lempicka
Which painter made the ceiling of the Sistine Chapel?|Michelangelo|Raphael|Botticelli|Titian
Which artist is known for drip painting in the abstract expressionist movement?|Jackson Pollock|Mark Rothko|Willem de Kooning|Franz Kline
# Art:hard
Who painted A Bar at the Folies-Bergère?|Édouard Manet|Edgar Degas|Auguste Renoir|Henri de Toulouse-Lautrec
Who painted A Sunday Afternoon on the Island of La Grande Jatte?|Georges Seurat|Paul Signac|Camille Pissarro|Paul Cézanne
Which painter made The Hay Wain?|John Constable|J. M. W. Turner|Thomas Gainsborough|George Stubbs
Who sculpted The Ecstasy of Saint Teresa?|Gian Lorenzo Bernini|Donatello|Antonio Canova|Benvenuto Cellini
Which artist painted The Third of May 1808?|Francisco Goya|Eugène Delacroix|Jacques-Louis David|Diego Velázquez
Which German printmaker engraved Melencolia I?|Albrecht Dürer|Lucas Cranach|Hans Holbein|Martin Schongauer
What is the technique of strong contrasts between light and dark called?|Chiaroscuro|Sfumato|Impasto|Grisaille
Which architect designed the Guggenheim Museum in Bilbao?|Frank Gehry|Renzo Piano|Norman Foster|Zaha Hadid
# Technology:easy
Which device is used to type letters into a computer?|Keyboard|Monitor|Speaker|Scanner
Which device moves a pointer on a computer screen?|Mouse|Printer|Router|Microphone
Which device puts documents onto paper?|Printer|Webcam|Modem|Headset
What is the screen of a desktop computer called?|Monitor|Tower|Trackpad|Charger
What is the common name for the worldwide network of computer networks?|Internet|Intranet|Bluetooth|Ethernet cable
Which company makes the Windows operating system?|Microsoft|Apple|Google|IBM
Which company makes the PlayStation consoles?|Sony|Nintendo|Microsoft|Sega
What is a secret string of characters used to log in?|Password|Username|Cookie|Domain
Which short-range wireless technology commonly links phones to headphones?|Bluetooth|Fibre optic|Ethernet|Dial-up
What is unwanted bulk email called?|Spam|Cache|Firmware|Bandwidth
What is a copy of data kept in case the original is lost?|Backup|Shortcut|Download|Pop-up
What is the main circuit board of a computer called?|Motherboard|Sound card|Power supply|Hard drive
What is the program used to view web pages called?|Browser|Compiler|Spreadsheet|Driver
# Technology:medium
Which company bought Android Inc. in 2005?|Google|Microsoft|Amazon|Nokia
What is the decimal value of the binary number 1010?|10|8|12|5
What is software designed to harm a computer called?|Malware|Firmware|Freeware|Middleware
What is a fraudulent message designed to steal login details called?|Phishing|Caching|Tethering|Mirroring
What does a VPN create across a public network?|An encrypted tunnel|A faster processor|A printed copy|A second screen
Which markup language gives web pages their structure?|HTML|CSS|SQL|FTP
How many values can a single bit take?|Two|Eight|Four|Sixteen
What is permanent software stored in a hardware device called?|Firmware|Shareware|Spyware|Groupware
# Technology:hard
Who designed the Analytical Engine, a mechanical general-purpose computer?|Charles Babbage|Blaise Pascal|Gottfried Leibniz|Herman Hollerith
Which 1947 Bell Labs invention replaced many vacuum tubes?|Transistor|Integrated circuit|Microprocessor|Magnetron
What was the first commercially available single-chip microprocessor from Intel?|4004|8008|8080|8086
Which network, funded by ARPA, was a forerunner of the internet?|ARPANET|Ethernet|Usenet|CYCLADES
Who is credited with inventing Ethernet with colleagues at Xerox PARC?|Robert Metcalfe|Vint Cerf|Douglas Engelbart|Claude Shannon
Which layer of the OSI model handles routing between networks?|Network layer|Session layer|Data link layer|Presentation layer
What is the term for a flaw unknown to the vendor when attackers exploit it?|Zero-day|Backdoor|Rootkit|Worm
Which encoding represents Unicode characters using one to four bytes and keeps ASCII unchanged?|UTF-8|UTF-16|UTF-32|EBCDIC
# Mathematics:easy
What is 7 multiplied by 8?|56|54|48|64
What is half of 90?|45|40|50|35
How many sides does a triangle have?|3|4|5|6
What is 100 divided by 4?|25|20|40|50
What is 15 plus 27?|42|32|41|52
What is the name of a shape with four equal sides and four right angles?|Square|Rhombus|Trapezium|Kite
What is the perimeter of a rectangle measuring 5 by 3?|16|15|8|30
# Mathematics:medium
What is the area of a circle with radius 3?|9π|6π|3π|12π
What is the solution of 4x − 3 = 25?|7|6|8|22
What is the mean of 4, 6, 8 and 10?|7|6|8|9
What is the lowest common multiple of 6 and 8?|24|48|14|12
How many degrees do the interior angles of a triangle sum to in Euclidean geometry?|180|90|120|270
What is 3 to the power of 4?|81|12|64|27
What is the value of 5 squared minus 3 squared?|16|4|34|8
What is the next number in the Fibonacci sequence 1, 1, 2, 3, 5, 8?|13|11|12|16
What is 15% of 80?|12|15|8|16
What is the volume of a cube with edge length 4?|64|16|48|12
How many ways can three distinct books be arranged in a row?|6|3|9|8
# Mathematics:hard
What is the derivative of the natural logarithm of x, for positive x?|1/x|x|e^x|ln x
What is the integral of 2x from 0 to 3?|9|6|3|18
How many diagonals does a regular octagon have?|20|16|28|40
What is the value of i raised to the fourth power?|1|−1|i|−i
How many distinct ways can a committee of 2 be chosen from 5 people?|10|20|5|25
How many positive divisors does 36 have?|9|8|10|7
Which number is the base of the natural logarithm, to two decimal places?|2.72|3.14|1.62|1.41
What is the limit of sin(x)/x as x approaches 0 in radians?|1|0|∞|π
How many edges does a regular icosahedron have?|30|20|12|60
# General Knowledge:easy
How many days are there in a leap year?|366|365|364|367
What colour is a ripe banana usually?|Yellow|Blue|Purple|White
How many hours are there in a day?|24|12|36|48
Which season follows winter?|Spring|Summer|Autumn|Monsoon
In which direction does the Sun rise?|East|West|North|South
What is frozen water called?|Ice|Steam|Dew|Fog
Which colour is associated with a traffic light meaning stop?|Red|Green|Amber|Blue
How many letters are in the English alphabet?|26|24|28|30
What is the last month of the year?|December|November|January|October
Which meal is usually eaten first in the morning?|Breakfast|Supper|Lunch|Dinner
# General Knowledge:medium
What is the currency of the United Kingdom?|Pound sterling|Euro|Franc|Krone
How many years are in a century?|100|10|1000|50
What is a period of ten years called?|Decade|Century|Fortnight|Millennium
How many days are in a fortnight?|14|7|10|30
What is the currency of the United States?|Dollar|Pound|Peso|Rupee
What does the Latin abbreviation 'e.g.' mean?|For example|That is|And others|Compare
How many cards are in a standard pack excluding jokers?|52|48|54|36
What is the study of coins and currency called?|Numismatics|Philately|Heraldry|Genealogy
What is the collecting and study of postage stamps called?|Philately|Numismatics|Deltiology|Lepidoptery
Which precious stone is traditionally green?|Emerald|Ruby|Sapphire|Topaz
How many items are in a gross?|144|12|100|120
# General Knowledge:hard
What is the fear of confined spaces called?|Claustrophobia|Agoraphobia|Acrophobia|Arachnophobia
What is a word formed from the initials of other words and pronounced as a word?|Acronym|Anagram|Antonym|Eponym
What is the study of the origins of words called?|Etymology|Entomology|Semantics|Phonetics
What is the collective term for the study of flags?|Vexillology|Heraldry|Sigillography|Phaleristics
How many zeros follow the one in a googol?|100|10|1000|12
What is the dot over a lower-case i or j called?|Tittle|Serif|Cedilla|Umlaut
What is a sentence that uses every letter of the alphabet called?|Pangram|Lipogram|Anagram|Palindrome
What is a word that imitates the sound it describes called?|Onomatopoeia|Alliteration|Assonance|Hyperbole
In the NATO phonetic alphabet, which word stands for Q?|Quebec|Queen|Quartz|Quito
How many stone make a hundredweight in the imperial system?|8|10|14|20
# Music:easy
Which instrument do you beat with sticks to keep rhythm?|Drum|Flute|Violin|Harp
Which instrument is played by blowing and has holes covered by fingers, often taught in schools?|Recorder|Cello|Banjo|Timpani
What is a person who sings called?|Singer|Conductor|Composer|Luthier
How many lines are in a standard musical stave?|5|3|8|10
Which instrument has strings plucked while standing tall in an orchestra, with pedals?|Harp|Tuba|Clarinet|Cymbal
What is a group of singers performing together called?|Choir|Troupe|Panel|Squad
Which family of instruments does the trumpet belong to?|Brass|Strings|Woodwind|Percussion
Which family of instruments does the violin belong to?|Strings|Brass|Percussion|Keyboard
How many strings does a violin usually have?|4|5|6|3
Who leads an orchestra by beating time with a baton?|Conductor|Soloist|Librettist|Arranger
Which Liverpool group included John Lennon and Paul McCartney?|The Beatles|The Kinks|The Who|The Hollies
Who was known as the King of Rock and Roll?|Elvis Presley|Chuck Berry|Buddy Holly|Little Richard
What is the term for how fast a piece of music is played?|Tempo|Timbre|Pitch|Chord
Which singer is known as the King of Pop?|Michael Jackson|Prince|Stevie Wonder|George Michael
# Music:medium
Which composer continued to write major works after becoming deaf?|Ludwig van Beethoven|Franz Schubert|Joseph Haydn|Robert Schumann
What is the Italian term for playing softly?|Piano|Forte|Allegro|Legato
How many semitones are in an octave?|12|8|7|10
Which composer wrote the Messiah oratorio?|George Frideric Handel|Johann Sebastian Bach|Henry Purcell|Antonio Vivaldi
What is three or more notes sounded together called?|Chord|Interval|Scale|Motif
Which singer and guitarist fronted Nirvana?|Kurt Cobain|Eddie Vedder|Chris Cornell|Layne Staley
Which jazz trumpeter was nicknamed Satchmo?|Louis Armstrong|Dizzy Gillespie|Chet Baker|Count Basie
# Music:hard
Which composer's Symphony No. 9 is known as From the New World?|Antonín Dvořák|Bedřich Smetana|Leoš Janáček|Gustav Mahler
Who composed the piano suite Pictures at an Exhibition?|Modest Mussorgsky|Alexander Borodin|Nikolai Rimsky-Korsakov|Mily Balakirev
Which composer is associated with developing the twelve-tone method?|Arnold Schoenberg|Béla Bartók|Paul Hindemith|Maurice Ravel
What is an Italian marking for gradually slowing down?|Ritardando|Accelerando|Staccato|Sforzando
Which clef is also called the F clef?|Bass clef|Treble clef|Alto clef|Tenor clef
Who composed the opera The Barber of Seville?|Gioachino Rossini|Gaetano Donizetti|Vincenzo Bellini|Giuseppe Verdi
Which composer wrote the ballet Romeo and Juliet in the 1930s?|Sergei Prokofiev|Dmitri Shostakovich|Aram Khachaturian|Reinhold Glière
What is a repeated bass pattern in a composition called?|Ostinato|Cadenza|Coda|Fermata
Which mode is equivalent to the white keys from D to D?|Dorian|Phrygian|Mixolydian|Aeolian
Which composer wrote Boléro?|Maurice Ravel|Claude Debussy|Erik Satie|Gabriel Fauré
# Sports:easy
Which sport uses a bat, a ball and wickets?|Cricket|Baseball|Hockey|Lacrosse
In which sport do players shoot a ball through a hoop?|Basketball|Volleyball|Handball|Water polo
Which sport is played at Wimbledon?|Tennis|Golf|Rowing|Badminton
In which sport do you use a shuttlecock?|Badminton|Squash|Table tennis|Racquetball
Which sport takes place in a pool with lanes?|Swimming|Fencing|Archery|Skiing
In which sport do players use a club to hit a ball into holes?|Golf|Croquet|Polo|Curling
Which sport uses a bow and arrows?|Archery|Shot put|Judo|Skating
What do footballers mainly use to move the ball?|Feet|Hands|Sticks|Rackets
In which sport do competitors wear gloves and fight in a ring?|Boxing|Wrestling|Karate|Fencing
Which sport is played on ice with a puck?|Ice hockey|Curling|Figure skating|Speed skating
# Sports:medium
How many players are on a rugby union team on the field?|15|13|11|16
How many players does a netball team have on court?|7|5|6|9
Which sport is played by riders on horseback using long mallets?|Polo|Croquet|Lacrosse|Hurling
What is the score called in tennis when a player has no points?|Love|Nil|Duck|Zip
In which country did sumo wrestling originate?|Japan|China|Mongolia|Korea
What is a batter's score of zero called in cricket?|A duck|A maiden|A bye|A yorker
Which martial art's name means 'gentle way'?|Judo|Karate|Taekwondo|Kendo
How many points is a touchdown worth in American football, before any conversion?|6|7|3|2
Which sport features a scrum and a line-out?|Rugby union|Gaelic football|American football|Australian rules football
In which sport do teams sweep the ice in front of a sliding stone?|Curling|Bobsleigh|Luge|Bandy
How many players does a basketball team have on court?|5|6|7|9
# Sports:hard
In golf, what is one stroke under par on a hole called?|Birdie|Eagle|Bogey|Par
Which fencing weapon has right of way and a target limited to the torso?|Foil|Épée|Bayonet|Rapier
What is the maximum break in snooker without free balls?|147|155|140|167
Which athletics event uses a hollow tube passed between teammates?|Relay|Steeplechase|Heptathlon|Javelin
In which sport is the Stanley Cup contested?|Ice hockey|Basketball|Baseball|American football
In cricket, which dismissal is abbreviated lbw?|Leg before wicket|Left batting wide|Long ball wicket|Leg bye wide
Which rowing position steers the boat without pulling an oar?|Coxswain|Stroke|Bowman|Sculler
In tennis, what is winning all four major singles titles in one calendar year called?|Grand Slam|Career triple|Golden Set|Tour Masters
In gymnastics, which apparatus do men use that women do not in artistic competition?|Rings|Vault|Floor|Uneven bars
# Food:easy
Which fruit is cider usually made from?|Apple|Pear|Grape|Plum
What is bread mainly made from?|Flour|Butter|Sugar|Eggshell
Which animal product is used to make butter?|Cream|Egg white|Gelatine|Lard
Which food do hens lay?|Eggs|Cheese|Honey|Butter
What is the Italian dish of a flat round base with toppings baked in an oven?|Pizza|Lasagne|Gnocchi|Risotto
Which vegetable are chips usually made from?|Potato|Carrot|Turnip|Onion
What is dried grape called?|Raisin|Prune|Date|Fig
Which drink is made by infusing leaves of Camellia sinensis?|Tea|Coffee|Cocoa|Lemonade
What is the sweet food made by bees?|Honey|Syrup|Treacle|Jam
Which fruit has a yellow peel and very sour juice?|Lemon|Banana|Mango|Pineapple
What is cocoa the main source of?|Chocolate|Vanilla|Caramel|Liquorice
Which red fruit is the base of ketchup?|Tomato|Strawberry|Cherry|Raspberry
# Food:medium
Which Spanish rice dish is traditionally cooked in a wide shallow pan?|Paella|Gazpacho|Tortilla|Churros
Which vegetable gives borscht its deep red colour?|Beetroot|Red cabbage|Radish|Tomato
What is the main ingredient of a meringue besides sugar?|Egg whites|Egg yolks|Cream|Flour
Which country does Parmigiano-Reggiano cheese come from?|Italy|France|Spain|Switzerland
What is the Japanese dish of thinly sliced raw fish served without rice?|Sashimi|Tempura|Teriyaki|Udon
Which thick Indian cooking fat is made by clarifying butter?|Ghee|Paneer|Raita|Lassi
Which purple-skinned vegetable is a key ingredient of both ratatouille and moussaka?|Aubergine|Beetroot|Radish|Okra
Which grain is used to make traditional porridge in Scotland?|Oats|Barley|Rye|Millet
Which fermented Korean side dish is commonly made with napa cabbage?|Kimchi|Natto|Sambal|Tsukemono
# Food:hard
Which compound makes chilli peppers taste hot?|Capsaicin|Piperine|Allicin|Menthol
Which vitamin is deficient in scurvy?|Vitamin C|Vitamin B1|Vitamin D|Vitamin K
What is the French term for a mixture of flour and fat used to thicken sauces?|Roux|Liaison|Jus|Coulis
Which protein network gives wheat dough its elasticity?|Gluten|Casein|Albumin|Collagen
Which plant's seed pods provide vanilla?|Orchid|Legume tree|Palm|Laurel
What is the term for cooking gently in liquid just below boiling?|Poaching|Braising|Searing|Blanching
Which Japanese stock is commonly made from kombu and dried bonito?|Dashi|Ponzu|Mirin|Shoyu
Which mould is used to ripen Roquefort cheese?|Penicillium roqueforti|Aspergillus oryzae|Rhizopus oligosporus|Penicillium camemberti
What is the process of briefly boiling then chilling vegetables called?|Blanching|Poaching|Curing|Proofing
Which acid is chiefly responsible for the sourness of vinegar?|Acetic acid|Citric acid|Lactic acid|Malic acid
"""

QUESTIONS = parse(_DATA) + parse(superquiz_older_pinned.DATA)
