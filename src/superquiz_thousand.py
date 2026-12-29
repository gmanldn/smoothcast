"""Twenty offline mini-decks. Each row holds one answer and its associated clues.
Clues within each row progress from introductory to more specialist.
"""
from __future__ import annotations

import random

_DATA = """
# Literature|Who wrote the book “{}”?
Jane Austen|Persuasion|Emma|Mansfield Park|Northanger Abbey|Lady Susan
Charles Dickens|A Tale of Two Cities|Great Expectations|Bleak House|Little Dorrit|Barnaby Rudge
Agatha Christie|Death on the Nile|Murder on the Orient Express|The ABC Murders|Crooked House|Endless Night
George Orwell|Nineteen Eighty-Four|Homage to Catalonia|Burmese Days|Coming Up for Air|Keep the Aspidistra Flying
Toni Morrison|Song of Solomon|The Bluest Eye|Sula|Jazz|A Mercy
Margaret Atwood|The Blind Assassin|The Testaments|Alias Grace|Oryx and Crake|The Edible Woman
Stephen King|Carrie|The Shining|Misery|The Green Mile|Duma Key
Kazuo Ishiguro|Never Let Me Go|An Artist of the Floating World|Klara and the Sun|The Buried Giant|A Pale View of Hills
John Steinbeck|Of Mice and Men|The Grapes of Wrath|East of Eden|Cannery Row|The Winter of Our Discontent
Virginia Woolf|Mrs Dalloway|To the Lighthouse|Orlando|The Waves|Jacob’s Room

# Film|Who directed the film {}?
Steven Spielberg|Jaws (1975)|E.T. the Extra-Terrestrial|Catch Me If You Can|Minority Report|Bridge of Spies
Christopher Nolan|Inception|Oppenheimer|Dunkirk (2017)|The Prestige|Insomnia (2002)
Kathryn Bigelow|The Hurt Locker|Zero Dark Thirty|Point Break (1991)|Detroit (2017)|Strange Days (1995)
Alfred Hitchcock|Rear Window (1954)|The Birds (1963)|North by Northwest|Rope (1948)|Shadow of a Doubt (1943)
Hayao Miyazaki|Howl’s Moving Castle|My Neighbour Totoro|Princess Mononoke|The Wind Rises (2013)|Porco Rosso
Martin Scorsese|Goodfellas|The Wolf of Wall Street|Taxi Driver (1976)|The Departed|The Age of Innocence (1993)
Sofia Coppola|Lost in Translation|Marie Antoinette (2006)|The Virgin Suicides|Priscilla (2023)|The Beguiled (2017)
Ridley Scott|Gladiator (2000)|Alien (1979)|Thelma & Louise|The Martian|The Duellists
Bong Joon Ho|Parasite (2019)|Snowpiercer (2013)|Okja|Memories of Murder|Mother (2009, South Korea)
James Cameron|Terminator 2: Judgment Day|Avatar (2009)|Aliens (1986)|True Lies (1994)|The Abyss

# Music|Which act released the album “{}”?
The Beatles|Sgt. Pepper’s Lonely Hearts Club Band|Let It Be|Revolver|Rubber Soul|Help! (1965)
Beyoncé|Lemonade (2016)|Cowboy Carter|Renaissance (2022)|Dangerously in Love|4 (2011)
Taylor Swift|1989 (2014)|Red (2012)|Folklore (2020)|Speak Now (2010)|Evermore (2020)
Queen|A Night at the Opera (1975)|News of the World (1977)|The Game (1980)|A Day at the Races|Sheer Heart Attack
David Bowie|Let’s Dance (1983)|Blackstar (2016)|Hunky Dory|Low (1977)|Lodger (1979)
Madonna|Like a Virgin|True Blue (1986)|Ray of Light|Confessions on a Dance Floor|Bedtime Stories (1994)
Radiohead|OK Computer|Kid A|In Rainbows|The Bends|A Moon Shaped Pool
Rihanna|Good Girl Gone Bad|Loud (2010)|Anti (2016)|Unapologetic|Music of the Sun
Pink Floyd|The Dark Side of the Moon|The Wall (1979)|Wish You Were Here (1975)|Animals (1977)|Meddle
Prince|1999 (1982)|Sign o’ the Times|Dirty Mind (1980)|Controversy (1981)|Lovesexy

# Classical Music|Who composed the music for {}?
Wolfgang Amadeus Mozart|the opera The Abduction from the Seraglio|the Jupiter Symphony|Don Giovanni|Così fan tutte|Idomeneo
Ludwig van Beethoven|the Moonlight Sonata|Für Elise|the Eroica Symphony|the Emperor Concerto|the opera Fidelio
Pyotr Ilyich Tchaikovsky|The Nutcracker|the ballet The Sleeping Beauty|the 1812 Overture|Eugene Onegin|the Manfred Symphony
Giuseppe Verdi|Nabucco|the opera Macbeth (1847)|Rigoletto|Il trovatore|Un ballo in maschera
Giacomo Puccini|Madama Butterfly|Manon Lescaut (1893)|La fanciulla del West|Turandot (left unfinished)|Gianni Schicchi
Johann Sebastian Bach|the Brandenburg Concertos|the Mass in B minor|the St Matthew Passion|The Well-Tempered Clavier|The Musical Offering
George Frideric Handel|the oratorio Israel in Egypt|the coronation anthem Zadok the Priest|Music for the Royal Fireworks|the oratorio Samson|the opera Rinaldo
Richard Wagner|the Ring cycle|The Flying Dutchman (opera)|Tristan und Isolde|Lohengrin|Parsifal
Igor Stravinsky|the Symphony of Psalms|the ballet The Fairy’s Kiss|Petrushka|Pulcinella|The Rake’s Progress
Benjamin Britten|the opera Albert Herring|The Young Person’s Guide to the Orchestra|the opera Death in Venice|Billy Budd (opera)|The Turn of the Screw (opera)

# Art|Which artist painted {}?
Vincent van Gogh|Irises (1889)|the Arles Sunflowers series|Café Terrace at Night|The Potato Eaters|Wheatfield with Crows
Claude Monet|Woman with a Parasol (1875)|Impression, Sunrise|the Rouen Cathedral series|the Haystacks series at Giverny|The Magpie (1868–69)
Leonardo da Vinci|the portrait Lady with an Ermine|The Last Supper in Milan|Saint John the Baptist (the Louvre portrait with an upraised finger)|Virgin of the Rocks|Ginevra de’ Benci
Frida Kahlo|The Two Fridas|Self-Portrait with Thorn Necklace and Hummingbird|The Broken Column|Henry Ford Hospital (1932)|The Wounded Deer
Pablo Picasso|The Weeping Woman (1937)|Les Demoiselles d’Avignon|The Old Guitarist|Girl before a Mirror (1932)|Three Musicians (1921)
Salvador Dalí|The Persistence of Memory|Christ of Saint John of the Cross (1951)|Swans Reflecting Elephants|The Elephants (1948)|The Metamorphosis of Narcissus
Johannes Vermeer|Girl Reading a Letter at an Open Window|The Milkmaid in the Rijksmuseum|View of Delft|The Art of Painting in Vienna|The Lacemaker in the Louvre
Edvard Munch|The Sick Child (Norwegian painting begun in 1885)|Madonna (1890s Norwegian work)|Anxiety (1894)|The Dance of Life (1899–1900)|Evening on Karl Johan Street
Edward Hopper|Gas (1940)|Automat (1927)|Chop Suey (1929)|House by the Railroad|Early Sunday Morning (1930)
René Magritte|The Son of Man (1964)|The Treachery of Images|Golconda (1953)|Time Transfixed|The False Mirror (1929)

# Geography|In which country would you find the city of {}?
Canada|Vancouver|Toronto|Winnipeg|Halifax in Nova Scotia|Saskatoon
Mexico|Cancún|Guadalajara in Jalisco|Monterrey in Nuevo León|Puebla|Oaxaca de Juárez
South Africa|Cape Town|Johannesburg|Durban|Bloemfontein|Gqeberha
India|Mumbai|Kolkata|Jaipur|Hyderabad in Telangana|Kochi in Kerala
Vietnam|Hanoi|Ho Chi Minh City|Da Nang|Huế|Cần Thơ
Türkiye|Istanbul|Ankara|Antalya|İzmir|Gaziantep
Morocco|Marrakesh|Casablanca|Fez|Tangier|Agadir
Germany|Hamburg|Munich|Leipzig|Düsseldorf|Bielefeld
New Zealand|Auckland|Wellington on the North Island|Christchurch in Canterbury|Dunedin in Otago|Rotorua
Argentina|Buenos Aires|Rosario in Santa Fe province|Mendoza at the foot of the Andes|Ushuaia|San Carlos de Bariloche

# Architecture|In which city is {}?
London|the Shard|the Elizabeth Tower at Westminster|the Barbican Centre|the Walkie Talkie at 20 Fenchurch Street|the Lloyd’s building by Richard Rogers
Paris|the Louvre Pyramid|the Arc de Triomphe at Place Charles de Gaulle|the Centre Pompidou at Beaubourg|the Palais Garnier|the Sainte-Chapelle on Île de la Cité
Barcelona|the Sagrada Família|Park Güell|Casa Batlló|La Pedrera by Gaudí|the Palau de la Música Catalana
New York City|the Empire State Building|One World Trade Center|the Chrysler Building|the Flatiron Building on Fifth Avenue|the Seagram Building
Rome|the Pantheon in Piazza della Rotonda|the Trevi Fountain|the Spanish Steps|the Baths of Caracalla|the MAXXI museum by Zaha Hadid
Sydney|the Opera House at Bennelong Point|the Harbour Bridge beside the Rocks district|the Queen Victoria Building on George Street|the Anzac Bridge over Johnstons Bay|the Dr Chau Chak Wing Building
Dubai|the Burj Khalifa|the sail-shaped Burj Al Arab|the Museum of the Future on Sheikh Zayed Road|the Cayan Tower|the hotel Atlantis, The Palm
Shanghai|the Oriental Pearl Tower|the Bund on the Huangpu River|the Jin Mao Tower|the World Financial Center in Pudong|the Power Station of Art on the Huangpu
Istanbul|Hagia Sophia|the Blue Mosque of Sultan Ahmed|Topkapı Palace|the Galata Tower|Dolmabahçe Palace
Prague|the Charles Bridge over the Vltava|the Dancing House by Gehry and Milunić|St Vitus Cathedral at Hradčany|the Žižkov Television Tower|the Old Town Hall with the Orloj clock

# Transport|Which country contains the airport with IATA code {}?
United Kingdom|LHR|LGW|MAN|EDI|BHX
USA|JFK|LAX|ORD|SFO|IAD
France|CDG|ORY|NCE|LYS|MRS
Japan|HND|NRT|KIX|ITM|CTS
Australia|SYD|MEL|BNE|PER|ADL
Germany|FRA|MUC|BER|HAM|DUS
Spain|MAD|BCN|AGP|PMI|SVQ
Italy|FCO|MXP|VCE|NAP|BLQ
Canada|YYZ|YVR|YUL|YYC|YHZ
India|DEL|BOM|BLR|MAA|CCU

# Food|Which national cuisine is particularly associated with {}?
Japan|takoyaki|okonomiyaki|chawanmushi|oyakodon|kitsune udon
South Korea|bibimbap|tteokbokki|bulgogi|japchae|samgyetang
Mexico|chilaquiles|pozole|cochinita pibil|chiles en nogada|tlacoyos
Italy|arancini|ossobuco|ribollita|saltimbocca alla romana|bagna càuda
France|boeuf bourguignon|coq au vin|bouillabaisse|cassoulet|aligot
Thailand|pad thai|tom yum goong|tom kha gai|pad kra pao|khao soi from Chiang Mai
India|masala dosa|pav bhaji|vada pav|dhokla|dal baati churma
Greece|spanakopita|souvlaki|avgolemono soup|pastitsio|galaktoboureko
Spain|patatas bravas|gazpacho andaluz|salmorejo|fabada asturiana|pulpo a la gallega
Vietnam|bánh mì sandwiches|bún chả|bánh xèo|cao lầu|bún bò Huế

# Football|Which country is home to the football club {}?
England|Everton|Aston Villa|Crystal Palace|Ipswich Town|Wycombe Wanderers
Scotland|Celtic FC|Heart of Midlothian|Hibernian FC|Raith Rovers|Queen of the South
Italy|Juventus|AC Milan|Atalanta BC|Fiorentina|US Sassuolo
Spain|Atlético Madrid|Sevilla FC|Real Sociedad|Athletic Club of Bilbao|Rayo Vallecano
Germany|Bayern Munich|Borussia Dortmund|Bayer Leverkusen|Schalke 04|FC St Pauli
Portugal|Benfica|FC Porto|Sporting CP|SC Braga|Vitória de Guimarães
Netherlands|Ajax Amsterdam|PSV Eindhoven|Feyenoord|AZ Alkmaar|FC Twente
Argentina|Boca Juniors|River Plate of Buenos Aires|Newell’s Old Boys|Estudiantes de La Plata|Vélez Sarsfield
Brazil|Flamengo|Santos FC of São Paulo state|Fluminense|Palmeiras|Grêmio of Porto Alegre
France|Paris Saint-Germain|Olympique de Marseille|Olympique Lyonnais|RC Lens|Stade Rennais

# Sports|In which sport did {} win Olympic gold?
Swimming|Michael Phelps|Katie Ledecky|Ian Thorpe|Rebecca Adlington|Krisztina Egerszegi
Athletics|Usain Bolt|Mo Farah|Jessica Ennis-Hill|Eliud Kipchoge|Hicham El Guerrouj
Gymnastics|Simone Biles|Nadia Comăneci|Max Whitlock|Kohei Uchimura|Larisa Latynina
Cycling|Chris Hoy|Laura Kenny|Victoria Pendleton|Jason Kenny|Kristina Vogel
Rowing|Steve Redgrave|Matthew Pinsent|Helen Glover|Heather Stanning|Ekaterina Karsten
Tennis|Andy Murray|Serena Williams|Rafael Nadal|Belinda Bencic|Nicolás Massú
Boxing|Muhammad Ali, then Cassius Clay|Anthony Joshua|Nicola Adams|Katie Taylor|Félix Savón
Diving|Tom Daley|Greg Louganis|Matty Lee|Guo Jingjing|Fu Mingxia
Judo|Teddy Riner|Clarisse Agbegnenou|Lasha Bekauri|Shohei Ono|Ryoko Tani
Alpine skiing|Lindsey Vonn|Mikaela Shiffrin|Hermann Maier|Alberto Tomba|Janica Kostelić

# Television|Which TV series features the character {}?
Friends|Chandler Bing|Monica Geller|Gunther at Central Perk|Janice Litman-Goralnik|Estelle Leonard
The Simpsons|Homer Simpson|Ned Flanders|Seymour Skinner|Milhouse Van Houten|Troy McClure
Breaking Bad|Walter White|Jesse Pinkman|Skyler White|Hank Schrader|Gale Boetticher
Doctor Who|the Doctor’s companion Rose Tyler|the Time Lord known as the Master|Donna Noble|Rory Williams|Brigadier Lethbridge-Stewart
The Office (US)|Michael Scott of Dunder Mifflin|Dwight Schrute|Pam Beesly|Stanley Hudson|Creed Bratton of Scranton
Stranger Things|Eleven of Hawkins|Jim Hopper|Dustin Henderson|Robin Buckley|Eddie Munson
Game of Thrones|Jon Snow of the Night’s Watch|Arya Stark|Brienne of Tarth|Davos Seaworth|Petyr Baelish
The Wire|Jimmy McNulty|Omar Little|Stringer Bell|Lester Freamon|Bunk Moreland
Parks and Recreation|Leslie Knope|Ron Swanson|April Ludgate|Tom Haverford|Li’l Sebastian
Downton Abbey|Lady Mary Crawley|Violet Crawley|Charles Carson|Anna Bates|Thomas Barrow

# Nature|To which animal group does the {} belong?
Marsupials|koala|wombat|Tasmanian devil|quokka|numbat
Primates|gorilla|orangutan|ring-tailed lemur|slow loris|aye-aye
Rodents|guinea pig|beaver|capybara|chinchilla|agouti
Cetaceans|bottlenose dolphin|blue whale|harbour porpoise|narwhal|vaquita
Amphibians|common frog|fire salamander|great crested newt|axolotl|caecilian
Reptiles|Komodo dragon|green sea turtle|Gila monster|slow worm|tuatara
Birds|emperor penguin|ostrich|cassowary|kākāpō|hoatzin
Molluscs|garden snail|common octopus|giant clam|cuttlefish|chambered nautilus
Crustaceans|European lobster|hermit crab|woodlouse|acorn barnacle|Daphnia water flea
Arachnids|tarantula|emperor scorpion|sheep tick|harvestman|pseudoscorpion

# Biology|Which family of flowering plants includes {}?
Grasses|wheat|rice|bamboo|sugar cane|maize
Legumes|garden peas|lentils|peanuts|clover|wisteria
Rose family|pears|apples|strawberries|almonds|rowan trees
Nightshades|tomatoes|potatoes|aubergines|chilli peppers|petunias
Daisy family|sunflowers|dandelions|lettuce|artichokes|chicory
Mint family|thyme|basil|lavender|rosemary|oregano
Mustard family|cabbage|broccoli|radishes|watercress|horseradish
Carrot family|celery|parsley|coriander|fennel|parsnips
Gourd family|pumpkins|cucumbers|watermelons|courgettes|loofahs
Citrus family|oranges|lemons|grapefruits|kumquats|the curry leaf tree

# World History|Which country did {} lead as president or prime minister?
India|Jawaharlal Nehru|Indira Gandhi|Rajiv Gandhi|Manmohan Singh|Atal Bihari Vajpayee
South Africa|Nelson Mandela|Thabo Mbeki|Jacob Zuma|F. W. de Klerk|Kgalema Motlanthe
France|Charles de Gaulle|François Mitterrand|Jacques Chirac|Georges Pompidou|Valéry Giscard d’Estaing
USA|Abraham Lincoln|Theodore Roosevelt|Woodrow Wilson|Rutherford B. Hayes|Millard Fillmore
Canada|Justin Trudeau|Pierre Trudeau|Stephen Harper|Jean Chrétien|Kim Campbell
Australia|Julia Gillard|John Howard|Bob Hawke|Gough Whitlam|Harold Holt
Japan|Shinzo Abe|Fumio Kishida|Junichiro Koizumi|Yoshihide Suga|Shigeru Yoshida
New Zealand|Jacinda Ardern|Helen Clark|John Key|David Lange|Robert Muldoon
Brazil|Luiz Inácio Lula da Silva|Jair Bolsonaro|Dilma Rousseff|Fernando Henrique Cardoso|Juscelino Kubitschek
Israel|Golda Meir|David Ben-Gurion|Yitzhak Rabin|Shimon Peres|Menachem Begin

# British History|Who was the reigning English or British monarch in {}?
Elizabeth I|1588|1600|1572|1597|1563
James I|1605|1620|1611|1616|1623
Charles II|1666|1665|1678|1681|1673
George III|1776|1815|1789|1805|1768
Victoria|1900|1851|1887|1848|1867
Edward VII|1905|1908|1902|1904|1909
George V|1914|1918|1926|1932|1924
George VI|1939|1945|1948|1950|1937
Elizabeth II|1953|2012|1977|1966|1992
Henry VIII|1536|1510|1520|1545|1533

# Languages|In which language is “{}” a standard greeting or expression?
French|bonne nuit|merci beaucoup|bonne soirée|à bientôt|enchanté de faire votre connaissance
Spanish|buenos días|muchas gracias|hasta mañana|buenas noches|que te vaya bien
German|Guten Morgen|danke schön|auf Wiedersehen|gute Reise|herzlich willkommen
Italian|buongiorno|grazie mille|arrivederci|buona sera|in bocca al lupo
Portuguese|bom dia|muito obrigado|boa noite|até amanhã|seja bem-vindo
Dutch|goedemorgen|dank je wel|tot ziens|goedenavond|aangenaam kennis te maken
Polish|dzień dobry|dziękuję|dobranoc|do widzenia|miło mi cię poznać
Turkish|merhaba|teşekkür ederim|günaydın|iyi akşamlar|görüşmek üzere
Swahili|habari gani|asante sana|karibu sana|usiku mwema|tutaonana baadaye
Welsh|bore da|diolch yn fawr|nos da|prynhawn da|croeso cynnes

# Economics|What was the main currency unit in {} in 2020?
Rupee|Seychelles|Pakistan|Nepal|Sri Lanka|Mauritius
Dollar|Canada|Australia|New Zealand|Singapore|Jamaica
Peso|Mexico|Argentina|the Philippines|Chile|Colombia
Euro|Spain|Portugal|Finland|Slovakia|Latvia
Dinar|Kuwait|Jordan|Tunisia|Algeria|Bahrain
Pound|the United Kingdom|Egypt|Lebanon|Syria|Sudan
Franc|Guinea|Rwanda|Senegal|Cameroon|Djibouti
Riyal|Saudi Arabia|Qatar|Yemen
Shilling|Kenya|Uganda|Tanzania|Somalia
Krona|Sweden|Iceland
Leu|Romania|Moldova
Rand|South Africa
Baht|Thailand
Forint|Hungary
Zloty|Poland

# Technology|Which country is assigned the internet country code {}?
Germany|.de
France|.fr
Italy|.it
Japan|.jp
Canada|.ca
Australia|.au
New Zealand|.nz
Spain|.es
India|.in
Brazil|.br
China|.cn
Mexico|.mx
South Africa|.za
Sweden|.se
Ireland|.ie
Netherlands|.nl
Norway|.no
Denmark|.dk
Portugal|.pt
Poland|.pl
Austria|.at
Switzerland|.ch
Finland|.fi
Greece|.gr
Argentina|.ar
Belgium|.be
Singapore|.sg
South Korea|.kr
Türkiye|.tr
Indonesia|.id
Egypt|.eg
Kenya|.ke
Vietnam|.vn
Morocco|.ma
Hungary|.hu
Thailand|.th
Philippines|.ph
Peru|.pe
Croatia|.hr
Chile|.cl
Estonia|.ee
Slovenia|.si
Slovakia|.sk
Iceland|.is
Georgia|.ge
Montenegro|.me
Tuvalu|.tv
Colombia|.co
Laos|.la
Libya|.ly

# Chemistry|Which chemical formula matches {}?
H₂O|water
CO₂|carbon dioxide
NaCl|sodium chloride
O₂|molecular oxygen in its ordinary diatomic form
CH₄|methane
NH₃|ammonia
H₂O₂|hydrogen peroxide
CO|carbon monoxide
O₃|ozone
N₂|diatomic nitrogen
CaCO₃|calcium carbonate
NaHCO₃|sodium hydrogen carbonate
H₂SO₄|sulphuric acid
NaOH|sodium hydroxide
KCl|potassium chloride
C₆H₁₂O₆|glucose
C₂H₅OH|ethanol
C₁₂H₂₂O₁₁|sucrose
MgO|magnesium oxide
SO₂|sulphur dioxide
CaO|calcium oxide
Ca(OH)₂|calcium hydroxide
KNO₃|potassium nitrate
Na₂CO₃|sodium carbonate
Al₂O₃|aluminium oxide
Fe₂O₃|iron(III) oxide
FeO|iron(II) oxide
CuSO₄|anhydrous copper(II) sulphate
NaF|sodium fluoride
C₃H₈|propane
C₂H₆|ethane
C₂H₄|ethene
C₂H₂|ethyne
CH₃OH|methanol
CH₃COOH|ethanoic acid
HNO₃|nitric acid
H₃PO₄|phosphoric acid
Na₂SO₄|sodium sulphate
K₂CO₃|potassium carbonate
NH₄Cl|ammonium chloride
MgSO₄|anhydrous magnesium sulphate
Ca₃(PO₄)₂|tricalcium phosphate
AgNO₃|silver nitrate
BaSO₄|barium sulphate
Fe₃O₄|magnetite
SiO₂|silicon dioxide
ZnS|zinc sulphide
N₂O|dinitrogen monoxide
NO₂|nitrogen dioxide
Cu₂O|copper(I) oxide
"""

# Display formula digits as plain text so phone players can type them directly.
_DIGITS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_REVEAL = {
    "Literature": "“{}” was written by {}.",
    "Film": "The director of {} was {}.",
    "Music": "“{}” is a studio album by {}.",
    "Classical Music": "The score for {} is by {}.",
    "Art": "The artist behind {} was {}.",
    "Geography": "{} is in {}.",
    "Architecture": "You can visit {} in {}.",

    "Food": "{} is associated with the culinary traditions of {}.",
    "Football": "{} is based in {}.",
    "Sports": "Olympic gold: {} → {}.",
    "Television": "{} appears in {}.",
    "Nature": "Animal group: {} → {}.",
    "Biology": "Botanical match: {} → {}.",
    "World History": "{} held national office in {}.",

    "Languages": "“{}” is an expression in {}.",
    "Economics": "In 2020 the currency unit in {} was the {}.",
    "Technology": "{} is the country-code top-level domain for {}.",
    "Chemistry": "The formula for {} is {}.",
}


_AIRPORTS = {
    "LHR": "Heathrow", "LGW": "Gatwick", "MAN": "Manchester", "EDI": "Edinburgh", "BHX": "Birmingham",
    "JFK": "New York JFK", "LAX": "Los Angeles", "ORD": "Chicago O’Hare", "SFO": "San Francisco", "IAD": "Washington Dulles",
    "CDG": "Paris Charles de Gaulle", "ORY": "Paris Orly", "NCE": "Nice", "LYS": "Lyon", "MRS": "Marseille",
    "HND": "Tokyo Haneda", "NRT": "Narita", "KIX": "Kansai", "ITM": "Osaka Itami", "CTS": "New Chitose",
    "SYD": "Sydney", "MEL": "Melbourne", "BNE": "Brisbane", "PER": "Perth", "ADL": "Adelaide",
    "FRA": "Frankfurt", "MUC": "Munich", "BER": "Berlin Brandenburg", "HAM": "Hamburg", "DUS": "Düsseldorf",
    "MAD": "Madrid", "BCN": "Barcelona", "AGP": "Málaga", "PMI": "Palma de Mallorca", "SVQ": "Seville",
    "FCO": "Rome Fiumicino", "MXP": "Milan Malpensa", "VCE": "Venice Marco Polo", "NAP": "Naples", "BLQ": "Bologna",
    "YYZ": "Toronto Pearson", "YVR": "Vancouver", "YUL": "Montréal-Trudeau", "YYC": "Calgary", "YHZ": "Halifax",
    "DEL": "Delhi", "BOM": "Mumbai", "BLR": "Bengaluru", "MAA": "Chennai", "CCU": "Kolkata",
}
_REIGNS = {
    "Elizabeth I": "1558–1603", "James I": "1603–1625", "Charles II": "1660–1685 after the Restoration",
    "George III": "1760–1820", "Victoria": "1837–1901", "Edward VII": "1901–1910",
    "George V": "1910–1936", "George VI": "1936–1952", "Elizabeth II": "1952–2022", "Henry VIII": "1509–1547",
}


def _questions():
    rng = random.Random(10409)
    for section in _DATA.strip().split("# ")[1:]:
        header, *rows = section.strip().splitlines()
        topic, prompt = header.split("|")
        answers = {}
        for line in rows:
            answer, *clues = line.split("|")
            answers[answer.translate(_DIGITS)] = clues
        # Read across the columns first so every level gets a spread of answers.
        ranked = sorted((position, index, answer, clue)
                        for index, (answer, clues) in enumerate(answers.items())
                        for position, clue in enumerate(clues))
        for i, (_, _, answer, clue) in enumerate(ranked):
            wrong = rng.sample([other for other in answers if other != answer], 3)

            if topic == "Transport":
                why = f"{clue} identifies {_AIRPORTS[clue]} airport ({answer})."
            elif topic == "British History":
                why = f"{clue} falls in the reign of {answer} ({_REIGNS[answer]})."
            else:
                why = _REVEAL[topic].format(clue, answer)
            yield {"category": topic, "question": prompt.format(clue), "answer": answer,
                   "incorrect_answers": wrong, "difficulty": ("easy", "medium", "hard")[i * 3 // len(ranked)],
                   "explanation": why}


QUESTIONS = list(_questions())
