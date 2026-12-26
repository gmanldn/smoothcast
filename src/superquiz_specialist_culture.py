"""Authored offline questions for SuperQuiz's AI, language and screen categories (#9862). Data only.

Same line format as ``superquiz_specialist``, which parses it.
"""
from __future__ import annotations

DATA = """
# AI:easy
What do the letters AI stand for in computing?|Artificial intelligence|Automated information|Advanced interface|Analogue integration
What is a computer program that holds a text conversation with people called?|Chatbot|Compiler|Spreadsheet|Firewall
Which British mathematician proposed the imitation game as a test of machine intelligence?|Alan Turing|Charles Babbage|George Boole|Isaac Newton
Which IBM computer beat world chess champion Garry Kasparov in a 1997 match?|Deep Blue|Watson|Colossus|ENIAC
Which DeepMind program beat Lee Sedol at an ancient board game in 2016?|AlphaGo|AlphaFold|Deep Blue|Stockfish
What is the name for the field in which computers get better at a task from examples rather than hand-written rules?|Machine learning|Cloud computing|Desktop publishing|Version control
What is the collection of examples used to teach a model called?|Training data|Source code|Boot sector|Metadata cache
Which kind of computing model is loosely inspired by connected brain cells?|Neural network|Relational database|Linked list|File system
What is the technology that turns spoken words into written text called?|Speech recognition|Speech synthesis|Image compression|Optical character recognition
What is the technology that reads printed text from a scanned page called?|Optical character recognition|Speech recognition|Voice synthesis|Face detection
What is the branch of AI that interprets pictures and video called?|Computer vision|Natural language processing|Robotics kinematics|Data warehousing
What is the branch of AI that deals with understanding and producing text called?|Natural language processing|Computer vision|Path planning|Signal jamming
What is the usual name for the instruction a person types to a generative AI system?|Prompt|Patch|Kernel|Packet
What is it called when a language model states made-up information as if it were true?|Hallucination|Compilation|Defragmentation|Encryption
What is a machine that can carry out physical tasks automatically usually called?|Robot|Router|Server|Modem
Which science fiction writer set out the Three Laws of Robotics?|Isaac Asimov|Arthur C. Clarke|Philip K. Dick|H. G. Wells
Which IBM system won the quiz show Jeopardy! against human champions in 2011?|Watson|Deep Blue|HAL|Siri
What is the name of Apple's voice assistant?|Siri|Alexa|Cortana|Bixby
What is the name of Amazon's voice assistant?|Alexa|Siri|Cortana|Bixby
What is the computer in the film 2001: A Space Odyssey called?|HAL 9000|Skynet|WOPR|Deep Thought
What is a convincing fake video of a real person made with AI commonly called?|Deepfake|Screencast|Time-lapse|Hologram
What is an email filter doing when it sorts messages into junk and not junk?|Classification|Encryption|Compression|Rendering
# AI:medium
Who is credited with coining the term artificial intelligence for the 1956 Dartmouth workshop?|John McCarthy|Alan Turing|Claude Shannon|Norbert Wiener
Which 1960s program by Joseph Weizenbaum imitated a psychotherapist?|ELIZA|PARRY|SHRDLU|MYCIN
What is learning from examples that carry correct labels called?|Supervised learning|Unsupervised learning|Reinforcement learning|Rote caching
Which kind of learning looks for structure in data without any labels?|Unsupervised learning|Supervised learning|Reinforcement learning|Transfer learning
In which kind of learning does an agent improve by receiving rewards and penalties?|Reinforcement learning|Supervised learning|Clustering|Regression
What is it called when a model memorises its training data and performs poorly on new data?|Overfitting|Underfitting|Normalisation|Tokenisation
What is one complete pass through the training set called?|Epoch|Batch|Layer|Token
What are the units of text that a language model processes called?|Tokens|Pixels|Sectors|Sockets
Which optimisation method repeatedly steps downhill on a loss function?|Gradient descent|Binary search|Bubble sort|Depth-first search
Which training setting controls the size of each update step?|Learning rate|Batch size|Momentum term|Dropout rate
What is the name for the adjustable numbers on the connections of a neural network?|Weights|Registers|Pointers|Headers
Which clustering method assigns points to a chosen number of centroids?|k-means|k-nearest neighbours|Linear regression|Apriori
Which classifier applies a probability theorem while assuming features are independent?|Naive Bayes|Random forest|Support vector machine|Perceptron
What is a collection of many decision trees voting together called?|Random forest|Neural net|Bayesian network|Markov chain
Which search strategy for two-player games assumes the opponent plays their best reply?|Minimax|Hill climbing|Breadth-first search|Simulated annealing
Which programming language, dating from 1958, became a mainstay of early AI research?|Lisp|Fortran|COBOL|Pascal
Which logic programming language is built on facts and rules?|Prolog|Haskell|Assembly|Smalltalk
What is software that applies a specialist's rules to give advice called?|Expert system|Operating system|Version control system|Content delivery network
Which activation function outputs zero for negative inputs and passes positive inputs unchanged?|ReLU|Sigmoid|Tanh|Softmax
Which function turns a vector of scores into probabilities that add up to one?|Softmax|ReLU|Step function|Identity
What does the letter T stand for in the model family name GPT?|Transformer|Tensor|Turing|Token
What is it called when a model trained on one task is reused as the starting point for another?|Transfer learning|Federated learning|Active learning|Online learning
# AI:hard
Who introduced the perceptron in the late 1950s?|Frank Rosenblatt|Marvin Minsky|Herbert Simon|Allen Newell
Which two researchers wrote a 1969 book setting out the limits of single-layer networks?|Minsky and Papert|Newell and Simon|McCulloch and Pitts|Rumelhart and McClelland
Which logical function can a single-layer network not compute?|XOR|AND|OR|NAND
Which algorithm applies the chain rule layer by layer to find the gradients used to train a neural network?|Backpropagation|Expectation maximisation|Viterbi|Quicksort
Which deep network won the ImageNet competition by a wide margin in 2012?|AlexNet|LeNet|ResNet|VGG
Which recurrent architecture did Hochreiter and Schmidhuber introduce in 1997?|Long short-term memory|Gated recurrent unit|Echo state network|Boltzmann machine
Which kind of model trains two networks in competition, one producing fakes and the other judging them?|Generative adversarial network|Variational autoencoder|Diffusion model|Markov model
Which researcher, then a doctoral student in Montreal, is credited with inventing GANs in 2014?|Ian Goodfellow|Andrew Ng|Yann LeCun|Demis Hassabis
Researchers at which company wrote the 2017 paper that introduced the transformer architecture?|Google|IBM|Microsoft|Facebook
What problem arises when error signals shrink towards zero as they travel back through many layers?|Vanishing gradient|Exploding gradient|Mode collapse|Data leakage
Which regularisation technique randomly switches off units during training?|Dropout|Early stopping|Weight sharing|Data augmentation
Which heuristic search algorithm adds the cost so far to an estimate of the cost remaining?|A* search|Greedy best-first search|Uniform-cost search|Depth-first search
Which pruning technique lets a game search skip branches that cannot change the decision?|Alpha-beta pruning|Beam search|Cost-complexity pruning|Magnitude pruning
Which scientist's 1982 recurrent memory network now carries his name?|John Hopfield|Geoffrey Hinton|Terrence Sejnowski|David Rumelhart
Who wrote a pioneering self-learning checkers program at IBM and popularised the term machine learning?|Arthur Samuel|Christopher Strachey|Claude Shannon|Donald Michie
Which expert system of the 1970s advised on bacterial blood infections?|MYCIN|DENDRAL|XCON|PROSPECTOR
Which mobile robot built at SRI in the late 1960s reasoned about its own actions?|Shakey|Unimate|ASIMO|Elektro
Which checkers program from the University of Alberta won a world man-versus-machine title in 1994?|Chinook|TD-Gammon|Logistello|Deep Blue
Who introduced Q-learning in a 1989 doctoral thesis?|Chris Watkins|Richard Bellman|Richard Sutton|David Silver
Which measure is the share of items flagged as positive that really are positive?|Precision|Recall|Specificity|Accuracy
Which measure is the share of actual positives that a classifier finds?|Recall|Precision|Specificity|Prevalence
Which program by Terry Winograd followed English commands in a simulated world of blocks?|SHRDLU|STUDENT|PARRY|ELIZA
# Languages:easy
What is the official language of Austria?|German|Dutch|Hungarian|Czech
In which language does "bonjour" mean good day?|French|Italian|German|Dutch
What does the Spanish word "gracias" mean?|Thank you|Please|Goodbye|Sorry
What is the German word for yes?|Ja|Oui|Si|Da
What does the Italian word "ciao" express?|Hello or goodbye|Please|Thank you|Good luck
In which language does "konnichiwa" mean good afternoon?|Japanese|Korean|Thai|Vietnamese
What is the Russian word for no?|Nyet|Nein|Non|Ne
Which alphabet is used to write Russian?|Cyrillic|Greek|Latin|Armenian
What is the first letter of the Greek alphabet?|Alpha|Beta|Gamma|Omega
What is the last letter of the Greek alphabet?|Omega|Sigma|Zeta|Psi
Which language did the ancient Romans speak?|Latin|Greek|Etruscan|Aramaic
In which writing direction is Arabic read?|Right to left|Left to right|Top to bottom|Bottom to top
What is the German word for thank you?|Danke|Bitte|Hallo|Tschüss
What is the Spanish word for water?|Agua|Acqua|Eau|Wasser
What is the French word for cat?|Chat|Chien|Cheval|Canard
What does the German word "Hund" mean?|Dog|Cat|Horse|House
What is a word that means the opposite of another called?|Antonym|Synonym|Homonym|Acronym
What is a word with the same meaning as another called?|Synonym|Antonym|Homophone|Palindrome
What is a word made by rearranging the letters of another called?|Anagram|Acronym|Pun|Rebus
What is a word that imitates a sound, such as "buzz", an example of?|Onomatopoeia|Alliteration|Metaphor|Hyperbole
What are the full languages of hand movements used by many Deaf communities called?|Sign languages|Pidgin languages|Tonal languages|Classical languages
Which language, along with English, is official throughout Canada at federal level?|French|Spanish|Inuktitut|German
# Languages:medium
Who created the constructed language Esperanto?|L. L. Zamenhof|J. R. R. Tolkien|Johann Schleyer|Otto Jespersen
What is the main official language of Iran?|Persian|Arabic|Turkish|Kurdish
In which country has Amharic long been the main working language of the federal government?|Ethiopia|Kenya|Sudan|Somalia
From which European language did Afrikaans mainly develop?|Dutch|German|English|Portuguese
What is the name of the Korean alphabet?|Hangul|Hiragana|Kanji|Pinyin
Which Japanese script uses characters borrowed from Chinese?|Kanji|Hiragana|Katakana|Romaji
Which Japanese syllabary is mainly used for foreign loanwords?|Katakana|Hiragana|Kanji|Romaji
What is the official romanisation system for Mandarin in mainland China?|Pinyin|Wade-Giles|Yale|Jyutping
Which stone, found in 1799, carried a decree in three scripts?|Rosetta Stone|Behistun Inscription|Moabite Stone|Phaistos Disc
What do we call the smallest unit of sound that can change a word's meaning?|Phoneme|Morpheme|Grapheme|Lexeme
What do we call the smallest meaningful unit of a word?|Morpheme|Phoneme|Syllable|Clause
What is the study of the origin and history of words called?|Etymology|Entomology|Semiotics|Phonetics
What is a word formed from the initials of a phrase and said as one word called?|Acronym|Anagram|Eponym|Portmanteau
What is a blend of two words, such as "brunch", called?|Portmanteau|Compound|Contraction|Calque
In which kind of language can a change of pitch alone change a word's meaning?|Tonal|Inflected|Isolating|Creole
To which language family does Hungarian belong?|Uralic|Indo-European|Turkic|Caucasian
Which language of the western Pyrenees has no known living relatives?|Basque|Breton|Catalan|Occitan
Which official language of the European Union descends from a variety of Arabic?|Maltese|Sicilian|Ladino|Sardinian
To which branch of Indo-European does Welsh belong?|Celtic|Germanic|Italic|Slavic
What is the official language of Cambodia?|Khmer|Lao|Burmese|Thai
Which language is the most widely used lingua franca of East Africa?|Swahili|Zulu|Hausa|Yoruba
What is the unstressed central vowel heard at the start of "about" called?|Schwa|Diphthong|Umlaut|Glide
# Languages:hard
Who deciphered Egyptian hieroglyphs, announcing the breakthrough in 1822?|Jean-François Champollion|Thomas Young|Henry Rawlinson|Michael Ventris
Which language of ancient Italy, written in an alphabet adapted from Greek, is still only partly understood?|Etruscan|Latin|Sanskrit|Gothic
Which sound law describes consonant shifts that set Germanic languages apart?|Grimm's law|Lachmann's law|Grassmann's law|Zipf's law
In which grammatical case system is the subject of an intransitive verb treated like a transitive object?|Ergative-absolutive|Nominative-accusative|Tripartite|Direct-inverse
What kind of language builds words by stringing together clearly separable affixes, as Turkish does?|Agglutinative|Isolating|Fusional|Polysynthetic
What is a simplified contact language that nobody speaks natively called?|Pidgin|Creole|Dialect|Sociolect
What does a simplified contact language become once children acquire it as their first language?|Creole|Jargon|Koine|Argot
Which English-based creole is an official language of Papua New Guinea?|Tok Pisin|Sranan|Gullah|Bislama
Which Romance language is a national language of Switzerland alongside German, French and Italian?|Romansh|Friulian|Ladin|Occitan
Which liturgical language of Hinduism was codified by the grammarian Panini?|Sanskrit|Pali|Prakrit|Tamil
Which East Germanic language is known chiefly from Wulfila's Bible translation?|Gothic|Old Norse|Old Saxon|Frankish
In which phonetic category do the English sounds f and s belong?|Fricatives|Plosives|Nasals|Approximants
What is a word made by translating a foreign term part by part, such as French "gratte-ciel", called?|Calque|Cognate|Loanword|Neologism
What are words in different languages that descend from a common ancestral word called?|Cognates|Calques|Homographs|Eponyms
Which hypothesis holds that the language you speak shapes how you think?|Sapir-Whorf hypothesis|Universal grammar|Monogenesis hypothesis|Critical period hypothesis
Which linguist is most associated with the theory of universal grammar?|Noam Chomsky|Ferdinand de Saussure|Leonard Bloomfield|Roman Jakobson
Whose Course in General Linguistics, published in 1916, distinguished signifier from signified?|Ferdinand de Saussure|Edward Sapir|Noam Chomsky|Otto Jespersen
What term describes writing that alternates direction line by line, as some early Greek inscriptions do?|Boustrophedon|Palimpsest|Logography|Abjad
What is a writing system that normally records only consonants called?|Abjad|Abugida|Syllabary|Logography
What is a writing system in which each consonant carries an inherent vowel modified by marks called?|Abugida|Abjad|Alphabet|Logography
Which writing system of ancient Mesopotamia was made with wedge-shaped marks?|Cuneiform|Hieratic|Runic|Ogham
Which early medieval Irish script writes letters as strokes across a central line?|Ogham|Runic|Glagolitic|Uncial
# Film:easy
Which 1975 Steven Spielberg film features a great white shark?|Jaws|Piranha|Orca|The Abyss
In which 1994 Disney animated film does Simba flee after the death of his father?|The Lion King|Aladdin|Tarzan|The Jungle Book
What is the name of the toy cowboy in Toy Story?|Woody|Buzz|Rex|Slinky
Which wizard school does Harry Potter attend?|Hogwarts|Narnia|Rivendell|Camelot
Which British secret agent is known by the code number 007?|James Bond|Jason Bourne|Ethan Hunt|Jack Ryan
In which film does a young clownfish get lost and end up in a Sydney fish tank?|Finding Nemo|Shark Tale|The Little Mermaid|Ponyo
What colour is the ogre Shrek?|Green|Blue|Brown|Grey
In Frozen (2013), what is the name of the talking snowman?|Olaf|Sven|Kristoff|Hans
Which director made the 1997 film Titanic?|James Cameron|Ridley Scott|Peter Jackson|Martin Scorsese
Which actor played Jack Dawson in Titanic?|Leonardo DiCaprio|Brad Pitt|Matt Damon|Johnny Depp
In the Star Wars films, what is the weapon of a Jedi?|Lightsaber|Phaser|Blaster rifle|Vibroblade
Which creature is E.T. in the 1982 film of that name?|An alien|A robot|A dinosaur|A ghost
In Jurassic Park, what material preserved the ancient mosquito that carried dinosaur blood?|Amber|Ice|Tar|Salt
Which film series follows Frodo Baggins on a quest to Mordor?|The Lord of the Rings|The Chronicles of Narnia|Harry Potter|Willow
What is the name of the archaeologist played by Harrison Ford from 1981?|Indiana Jones|Allan Quatermain|Rick O'Connell|Benjamin Gates
Which nanny arrives by umbrella in a 1964 Disney musical?|Mary Poppins|Nanny McPhee|Maria von Trapp|Mrs Doubtfire
Which bear from Peru lives with the Brown family in London?|Paddington|Winnie-the-Pooh|Baloo|Rupert
In Home Alone (1990), what is the name of the boy left behind?|Kevin|Buzz|Charlie|Elliott
Which superhero's alter ego is Bruce Wayne?|Batman|Superman|Iron Man|Spider-Man
Which superhero's alter ego is Peter Parker?|Spider-Man|Ant-Man|Daredevil|The Flash
What annual Hollywood awards are nicknamed the Oscars?|Academy Awards|Golden Globe Awards|BAFTA Awards|Emmy Awards
Which Californian district is synonymous with the American film industry?|Hollywood|Beverly Hills|Burbank|Santa Monica
# Film:medium
Who directed the 1960 thriller Psycho?|Alfred Hitchcock|Billy Wilder|Orson Welles|John Ford
Who directed and starred in Citizen Kane (1941)?|Orson Welles|Charlie Chaplin|Howard Hawks|John Huston
In which 1942 film does Humphrey Bogart run Rick's Café Américain?|Casablanca|The Maltese Falcon|To Have and Have Not|Key Largo
Who directed The Godfather (1972)?|Francis Ford Coppola|Martin Scorsese|Sergio Leone|Brian De Palma
Which actress played Ellen Ripley in Alien (1979)?|Sigourney Weaver|Linda Hamilton|Jamie Lee Curtis|Carrie Fisher
Who composed the music for the original Star Wars film?|John Williams|Hans Zimmer|Ennio Morricone|Jerry Goldsmith
Which director made Pulp Fiction (1994)?|Quentin Tarantino|David Fincher|Joel Coen|Guy Ritchie
Which 1927 film is famous for ushering in the era of talking pictures?|The Jazz Singer|Metropolis|Sunrise|The General
Which 1937 film was Disney's first feature-length animation?|Snow White and the Seven Dwarfs|Pinocchio|Fantasia|Bambi
Which Japanese company made Spirited Away?|Studio Ghibli|Toei Animation|Madhouse|Kyoto Animation
Who directed Spirited Away (2001)?|Hayao Miyazaki|Isao Takahata|Satoshi Kon|Mamoru Hosoda
Which actor played Forrest Gump?|Tom Hanks|Robin Williams|Kevin Costner|Bill Murray
Who played Hannibal Lecter in The Silence of the Lambs (1991)?|Anthony Hopkins|Brian Cox|Gary Oldman|Jeremy Irons
Which 1962 David Lean epic starred Peter O'Toole?|Lawrence of Arabia|Doctor Zhivago|Ryan's Daughter|A Passage to India
What is the name of the sled revealed at the end of Citizen Kane?|Rosebud|Snowdrop|Bluebell|Starlight
Which 1999 film offers its hero a choice between a red pill and a blue pill?|The Matrix|Dark City|eXistenZ|Total Recall
Which director made Blade Runner (1982)?|Ridley Scott|James Cameron|John Carpenter|Paul Verhoeven
Which 2019 South Korean film won the Academy Award for Best Picture?|Parasite|Oldboy|Burning|Train to Busan
Which director made the Lord of the Rings film trilogy?|Peter Jackson|Guillermo del Toro|Sam Raimi|Chris Columbus
Which British studio is famous for Wallace and Gromit?|Aardman|Ealing|Hammer|Pinewood
What film term describes a list or sequence of sketches planning each shot?|Storyboard|Screenplay|Call sheet|Rough cut
Which crew member is in charge of the camera work and lighting on a film?|Cinematographer|Gaffer|Editor|Production designer
# Film:hard
Who directed the silent science fiction film Metropolis (1927)?|Fritz Lang|F. W. Murnau|G. W. Pabst|Ernst Lubitsch
Who directed Battleship Potemkin (1925)?|Sergei Eisenstein|Dziga Vertov|Vsevolod Pudovkin|Alexander Dovzhenko
Which 1922 film by F. W. Murnau was an unauthorised adaptation of Dracula?|Nosferatu|Vampyr|The Golem|Faust
Which 1948 film by Vittorio De Sica follows a father hunting for the stolen machine he needs for work?|Bicycle Thieves|Rome, Open City|Umberto D.|La Strada
Who directed The Seventh Seal (1957)?|Ingmar Bergman|Carl Theodor Dreyer|Andrei Tarkovsky|Michelangelo Antonioni
Who directed The 400 Blows (1959)?|François Truffaut|Jean-Luc Godard|Alain Resnais|Claude Chabrol
Who directed Tokyo Story (1953)?|Yasujiro Ozu|Kenji Mizoguchi|Akira Kurosawa|Mikio Naruse
Which Indian director made Pather Panchali (1955)?|Satyajit Ray|Ritwik Ghatak|Raj Kapoor|Guru Dutt
Which film was the first to win the Academy Award for Best Picture?|Wings|Cimarron|The Broadway Melody|Grand Hotel
Who was the first woman to win the Academy Award for Best Director?|Kathryn Bigelow|Jane Campion|Sofia Coppola|Lina Wertmüller
Which editing technique cuts abruptly forward within a single shot's action?|Jump cut|Match cut|Cross-cut|Dissolve
What is the French term for the arrangement of everything placed in front of the camera?|Mise-en-scène|Montage|Cinéma vérité|Auteur
Which plot device, popularised by Hitchcock, drives the story though its nature barely matters?|MacGuffin|Red herring|Deus ex machina|Chekhov's gun
Which combined camera move creates the dizzying effect seen in Vertigo?|Dolly zoom|Whip pan|Dutch angle|Crane shot
Who edited Raging Bull and became Martin Scorsese's long-term editor?|Thelma Schoonmaker|Dede Allen|Verna Fields|Anne V. Coates
Who directed the western Once Upon a Time in the West (1968)?|Sergio Leone|Sam Peckinpah|Sergio Corbucci|Howard Hawks
Which 1941 film was John Huston's first as director?|The Maltese Falcon|The Treasure of the Sierra Madre|High Sierra|The African Queen
Who directed the British film The Third Man (1949)?|Carol Reed|David Lean|Michael Powell|Anthony Asquith
Who composed the zither score for The Third Man?|Anton Karas|Bernard Herrmann|Max Steiner|Nino Rota
Which pair made The Red Shoes (1948) under the banner of The Archers?|Powell and Pressburger|Launder and Gilliat|the Boulting brothers|Merchant and Ivory
Which 1902 film by Georges Méliès shows a space capsule striking a giant face in the sky?|A Trip to the Moon|The Impossible Voyage|The Great Train Robbery|The Astronomer's Dream
Who directed Stalker (1979)?|Andrei Tarkovsky|Krzysztof Kieślowski|Andrzej Wajda|Sergei Parajanov
# Television:easy
What is the name of the yellow cartoon family's father in The Simpsons?|Homer|Peter|Fred|Hank
In Doctor Who, what is the Doctor's time machine called?|TARDIS|DeLorean|Enterprise|Liberator
Which children's programme features Tinky Winky, Dipsy, Laa-Laa and Po?|Teletubbies|Tweenies|The Fimbles|In the Night Garden
Which children's character drives a red van with a black and white cat called Jess?|Postman Pat|Fireman Sam|Bob the Builder|Noddy
What kind of animal is Peppa in the children's cartoon?|A pig|A rabbit|A mouse|A dog
Which London-set BBC soap takes place in Albert Square?|EastEnders|Coronation Street|Emmerdale|Hollyoaks
Which soap is set in the fictional town of Weatherfield?|Coronation Street|EastEnders|Emmerdale|Brookside
In which American sitcom do Ross, Rachel and Monica gather at the Central Perk coffee house?|Friends|Cheers|Seinfeld|Frasier
Which cartoon character lives in a pineapple under the sea?|SpongeBob SquarePants|Patrick Star|Squidward|Stingray
What is the name of Charlie Brown's pet beagle?|Snoopy|Pluto|Odie|Gromit
Which penguin of children's animation speaks a made-up language and lives in an igloo?|Pingu|Pororo|Tux|Chilly Willy
Which sheep leads the flock in a spin-off from Wallace and Gromit?|Shaun|Timmy|Bitzer|Larry
In which television contest do amateur bakers compete in a tent?|The Great British Bake Off|MasterChef|Ready Steady Cook|Come Dine with Me
Which quiz show offers contestants the lifeline "Ask the Audience"?|Who Wants to Be a Millionaire?|The Chase|Pointless|The Weakest Link
Which BBC quiz show is famous for the phrase "I've started so I'll finish"?|Mastermind|University Challenge|The Weakest Link|Eggheads
In which town do the Flintstones live?|Bedrock|Springfield|Quahog|South Park
Which starship does Captain Kirk command?|Enterprise|Voyager|Defiant|Galactica
Which talking dog solves mysteries with Shaggy?|Scooby-Doo|Muttley|Snoopy|Droopy
Which puppet frog hosts The Muppet Show?|Kermit|Gonzo|Fozzie|Rowlf
On which street do Big Bird and Elmo live?|Sesame Street|Coronation Street|Ramsay Street|Quality Street
Which sport is the focus of the BBC programme Match of the Day?|Football|Cricket|Rugby|Tennis
Which Australian cartoon puppy plays games with her younger sister Bingo?|Bluey|Lulu|Muffin|Judo
# Television:medium
Which Scottish engineer gave a pioneering public demonstration of television in 1926?|John Logie Baird|Alexander Graham Bell|James Watt|Alexander Fleming
In Breaking Bad, what subject did Walter White teach?|Chemistry|Physics|Biology|Mathematics
Which fantasy series was adapted from George R. R. Martin's A Song of Ice and Fire?|Game of Thrones|The Wheel of Time|The Witcher|Outlander
Which actor played Del Boy in Only Fools and Horses?|David Jason|Nicholas Lyndhurst|Leonard Rossiter|Ronnie Barker
Which comedy series centres on the Home Guard in Walmington-on-Sea?|Dad's Army|It Ain't Half Hot Mum|Allo 'Allo!|Hi-de-Hi!
Which actor played Mr Bean?|Rowan Atkinson|Rik Mayall|Stephen Fry|Hugh Laurie
In which series does Ricky Gervais play manager David Brent?|The Office|Extras|The IT Crowd|Peep Show
Which sitcom features the Irish priests of Craggy Island?|Father Ted|Black Books|The Vicar of Dibley|Rev
Who wrote and presented the natural history series Life on Earth (1979)?|David Attenborough|David Bellamy|Desmond Morris|Johnny Morris
Which American drama follows New Jersey mob boss Tony and his therapy sessions?|The Sopranos|Boardwalk Empire|The Wire|Ozark
In which city is The Wire set?|Baltimore|Philadelphia|Detroit|Chicago
Which actor played the title role in the BBC's Sherlock from 2010?|Benedict Cumberbatch|Martin Freeman|Jonny Lee Miller|Matt Smith
Which period drama follows the Crawley family and their servants?|Downton Abbey|Upstairs, Downstairs|Brideshead Revisited|Poldark
Who was the first actor to play the Doctor in Doctor Who?|William Hartnell|Patrick Troughton|Jon Pertwee|Tom Baker
Which science fiction anthology series was created by Charlie Brooker?|Black Mirror|Inside No. 9|The Twilight Zone|Humans
In which city is the bar in the sitcom Cheers?|Boston|Seattle|New York|Chicago
In Twin Peaks, whose murder does Agent Cooper investigate?|Laura Palmer|Audrey Horne|Donna Hayward|Maddy Ferguson
Which British spy series paired John Steed with Emma Peel?|The Avengers|The Saint|The Persuaders!|Department S
Which actor starred as Number Six in The Prisoner?|Patrick McGoohan|Roger Moore|Patrick Macnee|Robert Vaughn
Which sitcom features Hyacinth Bucket?|Keeping Up Appearances|The Good Life|To the Manor Born|Ever Decreasing Circles
Which American awards honour excellence in television?|Emmy Awards|Tony Awards|Grammy Awards|Obie Awards
What term describes a final unresolved moment that keeps viewers waiting for the next episode?|Cliffhanger|Cold open|Recap|Pilot
# Television:hard
In which year did the BBC Television Service begin regular high-definition broadcasts from Alexandra Palace?|1936|1926|1946|1953
Which American inventor transmitted the first fully electronic television image in 1927?|Philo Farnsworth|Vladimir Zworykin|Lee de Forest|Charles Jenkins
Which 1950s BBC science fiction serial featured a rocket scientist fighting alien menaces?|The Quatermass Experiment|A for Andromeda|Pathfinders in Space|The Trollenberg Terror
Who wrote The Singing Detective?|Dennis Potter|Alan Bleasdale|Jack Rosenthal|Alan Plater
Who wrote the drama Boys from the Blackstuff?|Alan Bleasdale|Dennis Potter|Jimmy McGovern|Willy Russell
Which 1966 BBC television play by Ken Loach highlighted homelessness?|Cathy Come Home|Up the Junction|The War Game|Kes
Who created the American anthology series The Twilight Zone?|Rod Serling|Gene Roddenberry|Ray Bradbury|Leslie Stevens
Which publicly owned British channel was set up to commission its programmes rather than make them itself?|Channel 4|BBC Two|ITV|Channel 5
Which pair created Fawlty Towers?|John Cleese and Connie Booth|Galton and Simpson|Croft and Perry|Clement and La Frenais
Which writing pair created Steptoe and Son?|Galton and Simpson|Clement and La Frenais|Croft and Perry|Esmonde and Larbey
Who composed the original Doctor Who theme realised by Delia Derbyshire?|Ron Grainer|Dudley Simpson|Barry Gray|Laurie Johnson
Which documentary series began in 1964 by interviewing young children and has revisited them since?|Seven Up!|Child of Our Time|Man Alive|The Family
Which puppetry technique did Gerry Anderson's team brand for Thunderbirds?|Supermarionation|Animatronics|Claymation|Dynamation
Which 1969 BBC art history series was presented by Kenneth Clark?|Civilisation|Ways of Seeing|The Shock of the New|The Ascent of Man
Which scientist presented The Ascent of Man (1973)?|Jacob Bronowski|James Burke|Carl Sagan|Magnus Pyke
Which astronomer presented the 1980 series Cosmos?|Carl Sagan|Patrick Moore|Fred Hoyle|Heinz Wolff
Which long-running BBC astronomy programme did Patrick Moore present from 1957?|The Sky at Night|Horizon|Tomorrow's World|Equinox
Which Danish crime drama follows detective Sarah Lund?|The Killing|The Bridge|Borgen|Wallander
Which colour television standard was adopted for UK broadcasting in the 1960s?|PAL|NTSC|SECAM|MAC
Who wrote the BBC nuclear war drama Threads (1984)?|Barry Hines|Alan Bleasdale|Dennis Potter|Troy Kennedy Martin
In which year did Channel 4 begin broadcasting?|1982|1975|1989|1967
Which American sketch comedy show, made in New York since 1975, has a different guest host each week?|Saturday Night Live|The Ed Sullivan Show|Laugh-In|SCTV
"""
