"""Authored offline questions for SuperQuiz's science specialist categories (#9862). Data only.

One question per line: ``prompt|answer|wrong|wrong|wrong``, in blocks headed ``# Category:level``.
Easy is familiar recall, medium is educated recall or reasoning, hard is specialist knowledge
or multi-step reasoning. Humanities live in ``superquiz_specialist_humanities``,
AI, languages and screen in ``superquiz_specialist_culture``, sport and transport in ``superquiz_specialist_sport``.
"""
from __future__ import annotations

import superquiz_specialist_culture
import superquiz_specialist_humanities
import superquiz_specialist_sport


def parse(block: str) -> list[dict[str, object]]:
    """The playable questions in a block of authored lines."""
    questions: list[dict[str, object]] = []
    category = difficulty = ""
    for line in block.splitlines():
        line = line.strip()
        if line.startswith("#"):
            category, _, difficulty = line[1:].strip().partition(":")
        elif line:
            prompt, answer, *wrong = line.split("|")
            questions.append({"question": prompt, "answer": answer, "incorrect_answers": wrong,
                              "category": category, "difficulty": difficulty})
    return questions


_DATA = """
# Physics:easy
What is the SI unit of electric potential difference?|Volt|Ampere|Ohm|Watt
What is the distance between two successive crests of a wave called?|Wavelength|Amplitude|Frequency|Period
What is the SI unit of power?|Watt|Ampere|Joule|Ohm
What is the SI unit of frequency?|Hertz|Decibel|Lumen|Tesla
What is the SI unit of electric current?|Ampere|Volt|Coulomb|Ohm
What is the SI base unit of mass?|Kilogram|Gram|Tonne|Newton
What is the SI base unit of thermodynamic temperature?|Kelvin|Celsius|Fahrenheit|Joule
Which force pulls a dropped apple towards the ground?|Gravity|Magnetism|Friction|Buoyancy
Which force opposes two surfaces sliding over each other?|Friction|Tension|Upthrust|Magnetism
What is the change of a liquid into a gas called?|Vaporisation|Condensation|Sublimation|Solidification
What is the change of a solid into a liquid called?|Melting|Freezing|Condensing|Deposition
Which instrument measures electric current?|Ammeter|Voltmeter|Barometer|Hygrometer
Which particle in an atomic nucleus has no electric charge?|Neutron|Proton|Electron|Positron
What is a particle of light called?|Photon|Phonon|Proton|Gluon
Which instrument is used to measure atmospheric pressure?|Barometer|Thermometer|Hygrometer|Anemometer
What is the bending of light as it passes from air into glass called?|Refraction|Reflection|Diffraction|Dispersion
Through which of these can sound not travel?|A vacuum|Water|Steel|Air
What is speed in a given direction called?|Velocity|Acceleration|Momentum|Impulse
Which poles of two magnets attract each other?|Opposite poles|Two north poles|Two south poles|Identical poles
What kind of energy does a moving object have because of its motion?|Kinetic energy|Chemical energy|Nuclear energy|Elastic energy
Which colour of visible light has the longest wavelength?|Red|Violet|Green|Blue
Which material is a good electrical conductor?|Copper|Rubber|Glass|Dry wood
# Physics:medium
Which of Newton's laws states that every action has an equal and opposite reaction?|Third law|First law|Second law|Zeroth law
Momentum is mass multiplied by which quantity?|Velocity|Acceleration|Force|Distance
What is the SI unit of pressure?|Pascal|Newton|Bar|Joule
What is the SI unit of electric charge?|Coulomb|Farad|Ampere|Weber
What is the SI unit of capacitance?|Farad|Henry|Coulomb|Siemens
What is the SI unit of magnetic flux density?|Tesla|Weber|Henry|Gauss
A 2 kg mass accelerates at 3 metres per second squared. What is the net force on it?|6 N|1.5 N|5 N|9 N
What current flows when 12 volts is applied across a 4 ohm resistor?|3 A|48 A|8 A|0.33 A
What is the combined resistance of two 10 ohm resistors in parallel?|5 ohms|20 ohms|10 ohms|100 ohms
Which electromagnetic waves have a wavelength just longer than visible red light?|Infrared|Ultraviolet|X-rays|Gamma rays
What is the change in observed frequency caused by relative motion called?|Doppler effect|Photoelectric effect|Hall effect|Tyndall effect
What do atoms of the same element with different neutron numbers form?|Isotopes|Isomers|Ions|Allotropes
Which type of radiation is stopped by a sheet of paper?|Alpha|Beta|Gamma|Neutron
In which process does a heavy nucleus split into lighter nuclei?|Nuclear fission|Nuclear fusion|Ionisation|Annihilation
What is absolute zero in degrees Celsius?|-273.15|-373.15|-100|-459.67
Which law says the extension of a spring is proportional to the load within its elastic limit?|Hooke's law|Boyle's law|Ohm's law|Lenz's law
At constant temperature, which law relates the pressure and volume of a gas?|Boyle's law|Charles's law|Hooke's law|Faraday's law
What is the property of a body to resist changes to its motion?|Inertia|Impulse|Torque|Elasticity
What is the turning effect of a force called?|Torque|Momentum|Impulse|Power
Which kind of wave oscillates parallel to its direction of travel?|Longitudinal|Transverse|Surface|Polarised
How is heat carried from the Sun to Earth?|Radiation|Conduction|Convection|Evaporation
What happens to the kinetic energy of an object if its speed doubles?|It quadruples|It doubles|It halves|It stays the same
# Physics:hard
Which principle limits how precisely position and momentum can both be known?|Uncertainty principle|Exclusion principle|Equivalence principle|Correspondence principle
Which principle forbids two identical fermions from occupying the same quantum state?|Pauli exclusion principle|Heisenberg uncertainty principle|Huygens principle|Fermat principle
Which constant relates a photon's energy to its frequency?|Planck constant|Boltzmann constant|Avogadro constant|Gravitational constant
Which effect, explained by Einstein in 1905, showed light delivering energy in quanta?|Photoelectric effect|Doppler effect|Faraday effect|Venturi effect
Which force binds quarks together inside protons?|Strong interaction|Weak interaction|Electromagnetism|Gravity
Which interaction is responsible for beta decay?|Weak interaction|Strong interaction|Gravity|Electrostatic force
Which particle mediates the electromagnetic force?|Photon|Gluon|W boson|Higgs boson
Which boson was announced as discovered at CERN in 2012?|Higgs boson|Z boson|W boson|Gluon
What is the quark content of a proton?|Two up and one down|One up and two down|Three up|Three down
Which law of thermodynamics says the entropy of an isolated system does not decrease?|Second law|First law|Zeroth law|Third law
What is the energy stored in a capacitor of capacitance C at voltage V?|Half C V squared|C V|C V squared|Half C squared V
Which law gives the direction of an induced current as opposing the change that causes it?|Lenz's law|Gauss's law|Coulomb's law|Stefan's law
Total radiated power from a black body is proportional to which power of absolute temperature?|Fourth|Second|Third|Fifth
A radioactive sample has a half-life of 5 days. What fraction remains after 15 days?|One eighth|One third|One sixth|One quarter
How does gravitational force change if the distance between two point masses doubles?|It falls to a quarter|It halves|It falls to an eighth|It doubles
Which phenomenon shows that light is a transverse wave?|Polarisation|Refraction|Interference|Diffraction
What is the phenomenon of zero electrical resistance below a critical temperature?|Superconductivity|Superfluidity|Semiconduction|Piezoelectricity
What name is given to the antiparticle of the electron?|Positron|Antiproton|Neutrino|Muon
In special relativity, what happens to a moving clock as seen by a stationary observer?|It runs slow|It runs fast|It stops|It runs backwards
Which equation describes how a quantum wave function evolves?|Schrödinger equation|Navier-Stokes equation|Drake equation|Nernst equation
Which number compares a flow speed with the local speed of sound?|Mach number|Reynolds number|Froude number|Weber number
The angle at which reflected light is completely polarised is named after whom?|Brewster|Snell|Huygens|Fresnel
# Chemistry:easy
What is the chemical symbol for nitrogen?|N|Ni|Ne|Na
What is the chemical symbol for oxygen?|O|Ox|Og|Om
What is the chemical symbol for iron?|Fe|Ir|In|I
What is the chemical symbol for sodium?|Na|So|Sd|S
What is the chemical symbol for helium?|He|H|Hl|Hm
What is the chemical symbol for carbon?|C|Ca|Cr|Co
What is the chemical symbol for zinc?|Zn|Z|Zi|Zc
What is formed when water freezes?|Ice|Steam|Brine|Fog
Which state of matter has a fixed volume but takes the shape of its container?|Liquid|Solid|Gas|Plasma
What is the common name for sodium chloride?|Table salt|Baking soda|Chalk|Bleach
Which of these is a metal?|Aluminium|Sulfur|Iodine|Argon
Which of these is a noble gas?|Neon|Chlorine|Nitrogen|Fluorine
Which form of carbon is used as the "lead" in pencils?|Graphite|Diamond|Fullerene|Coal
Which metal is liquid at ordinary room temperature?|Mercury|Lead|Tin|Zinc
What is the smallest unit of an element that keeps its chemical identity?|Atom|Cell|Electron|Crystal
What is the common name for solid carbon dioxide?|Dry ice|Black ice|Quicklime|Slush
Which gas is commonly used to fill party balloons so they float?|Helium|Argon|Oxygen|Carbon dioxide
What reddish-brown substance forms when iron corrodes in damp air?|Rust|Verdigris|Patina|Soot
What colour does blue litmus paper turn in an acid?|Red|Green|Yellow|White
What is a table that arranges the elements by atomic number called?|Periodic table|Truth table|Tide table|Times table
What name is given to a substance made of only one type of atom?|Element|Compound|Mixture|Solution
What is the chemical symbol for calcium?|Ca|Cl|Cm|Cu
# Chemistry:medium
What is the chemical symbol for tungsten?|W|Tu|Tg|Tn
What is the chemical symbol for lead?|Pb|Ld|Le|Pd
What is the chemical symbol for tin?|Sn|Ti|Tn|Si
What is the chemical symbol for copper?|Cu|Co|Cp|Cr
What is the chemical formula for methane?|CH4|C2H6|C2H4|C3H8
Which acid is found in vinegar?|Acetic acid|Citric acid|Lactic acid|Formic acid
What type of bond is formed by the attraction between oppositely charged ions?|Ionic|Covalent|Metallic|Hydrogen
What is an atom that has gained or lost electrons called?|Ion|Isotope|Isomer|Monomer
What does a catalyst do to a reaction's activation energy?|Lowers it|Raises it|Leaves it unchanged|Makes it infinite
Loss of electrons by a substance is known as what?|Oxidation|Reduction|Hydration|Neutralisation
What is the atomic number of oxygen?|8|6|16|10
Which group of the periodic table contains chlorine and iodine?|Halogens|Alkali metals|Noble gases|Alkaline earth metals
Which metals make up bronze, principally?|Copper and tin|Copper and zinc|Iron and carbon|Lead and tin
Which metals make up brass, principally?|Copper and zinc|Copper and tin|Iron and nickel|Aluminium and magnesium
What is produced besides water when an acid neutralises an alkali?|A salt|An ester|An alcohol|A polymer
Which gas is released when zinc reacts with dilute hydrochloric acid?|Hydrogen|Oxygen|Chlorine|Carbon dioxide
What is the common name for calcium carbonate rock used to make cement?|Limestone|Granite|Basalt|Gypsum
What is a liquid that dissolves another substance called?|Solvent|Solute|Precipitate|Residue
What are molecules with the same formula but different structures called?|Isomers|Isotopes|Allotropes|Polymers
Which scientist is credited with the first widely accepted periodic table of 1869?|Dmitri Mendeleev|John Dalton|Antoine Lavoisier|Marie Curie
Besides silicon, which element makes up silica?|Oxygen|Carbon|Calcium|Sulfur
Which functional group defines an alcohol?|Hydroxyl|Carboxyl|Carbonyl|Amino
# Chemistry:hard
What is the approximate value of the Avogadro constant per mole?|6.022 x 10^23|3.141 x 10^23|1.602 x 10^19|9.109 x 10^31
What is the molar mass of carbon dioxide in grams per mole, to the nearest whole number?|44|28|32|48
Which element has the highest electronegativity on the Pauling scale?|Fluorine|Oxygen|Chlorine|Nitrogen
What is the shape of a methane molecule?|Tetrahedral|Square planar|Trigonal planar|Linear
What is the bond angle in an ideal tetrahedral molecule, approximately?|109.5 degrees|90 degrees|120 degrees|180 degrees
Which principle predicts how an equilibrium shifts when disturbed?|Le Chatelier's principle|Hund's rule|Aufbau principle|Hess's law
Which law says an enthalpy change is independent of the route taken?|Hess's law|Raoult's law|Henry's law|Graham's law
Which process manufactures ammonia from nitrogen and hydrogen?|Haber process|Contact process|Solvay process|Ostwald process
Which process is used industrially to make sulfuric acid?|Contact process|Haber process|Bayer process|Hall-Heroult process
Which process converts ammonia into nitric acid?|Ostwald process|Solvay process|Frasch process|Haber process
From which ore is aluminium chiefly extracted?|Bauxite|Haematite|Galena|Cinnabar
Which metal is obtained from the ore galena?|Lead|Zinc|Tin|Mercury
What is the oxidation state of manganese in potassium permanganate?|+7|+2|+4|+6
How many moles of oxygen molecules are needed to burn one mole of methane completely?|2|1|3|4
What is the pH of a 0.001 mol per litre solution of a strong monoprotic acid?|3|1|11|0.001
Which orbitals are being filled across the first transition series?|3d|4f|3p|4d
What type of reaction joins monomers with the release of a small molecule such as water?|Condensation polymerisation|Addition polymerisation|Cracking|Substitution
Which carbon allotrope consists of a single atom-thick hexagonal sheet?|Graphene|Diamond|Buckminsterfullerene|Lonsdaleite
How many carbon atoms are in a molecule of buckminsterfullerene?|60|20|48|100
Which of these elements is named after the Swedish village of Ytterby?|Yttrium|Holmium|Thulium|Scandium
What is the conjugate base of the hydrogencarbonate ion?|Carbonate|Carbonic acid|Hydroxide|Carbon dioxide
What is the general formula of a non-cyclic alkane?|CnH2n+2|CnH2n|CnH2n-2|CnHn
# Biology:easy
What is the basic structural unit of living things?|Cell|Atom|Organ|Tissue
Which process do green plants use to make food from light?|Photosynthesis|Respiration|Digestion|Fermentation
What is the green pigment in leaves called?|Chlorophyll|Haemoglobin|Melanin|Keratin
Which molecule carries most genetic information in humans?|DNA|ATP|Insulin|Glucose
What do caterpillars turn into after metamorphosis?|Butterflies or moths|Beetles|Dragonflies|Grasshoppers
What is a young frog called before it grows legs?|Tadpole|Elver|Fry|Nymph
Which part of a plant mainly absorbs water from the soil?|Roots|Leaves|Flowers|Bark
Which class of animals feeds its young on milk?|Mammals|Reptiles|Amphibians|Fish
What do fish mainly use to take oxygen from water?|Gills|Lungs|Fins|Scales
Which of these is a fungus?|Mushroom|Fern|Moss|Seaweed
What is an animal that eats only plants called?|Herbivore|Carnivore|Omnivore|Parasite
What is the male part of a flower that produces pollen?|Stamen|Stigma|Sepal|Ovary
How many legs does an adult insect have?|Six|Eight|Ten|Four
How many legs does a spider have?|Eight|Six|Ten|Twelve
Which organelle contains most of a plant or animal cell's DNA?|Nucleus|Ribosome|Vacuole|Membrane
What is an animal with a backbone called?|Vertebrate|Invertebrate|Arthropod|Mollusc
Which part of a plant often develops into a fruit?|Ovary|Anther|Sepal|Stigma
Who is best known for the theory of evolution by natural selection, alongside Alfred Russel Wallace?|Charles Darwin|Gregor Mendel|Louis Pasteur|Robert Hooke
What structure surrounds a plant cell outside its membrane?|Cell wall|Nuclear envelope|Tonoplast|Cytoskeleton
Which of these animals is an amphibian?|Newt|Lizard|Crocodile|Turtle
What do bees collect from flowers to make honey?|Nectar|Sap|Resin|Dew
What is the process by which a seed begins to grow?|Germination|Pollination|Fertilisation|Transpiration
# Biology:medium
Which organelle is the main site of aerobic respiration?|Mitochondrion|Chloroplast|Ribosome|Golgi apparatus
Which organelle assembles proteins?|Ribosome|Lysosome|Vacuole|Centriole
In DNA, which base pairs with adenine?|Thymine|Guanine|Cytosine|Uracil
In RNA, which base replaces thymine?|Uracil|Adenine|Guanine|Inosine
What type of cell division produces gametes?|Meiosis|Mitosis|Binary fission|Budding
How are organisms without a true nucleus described?|Prokaryotes|Eukaryotes|Protists|Metazoans
Which plant tissue transports water upwards from the roots?|Xylem|Phloem|Cambium|Epidermis
Which plant tissue carries sugars made in the leaves?|Phloem|Xylem|Cortex|Pith
What is the loss of water vapour from leaves called?|Transpiration|Perspiration|Translocation|Osmosis
What is the movement of water across a partially permeable membrane called?|Osmosis|Diffusion of gas|Active transport|Phagocytosis
What are biological catalysts called?|Enzymes|Hormones|Antibodies|Lipids
Which monk's pea-plant experiments founded modern genetics?|Gregor Mendel|Charles Darwin|Jean-Baptiste Lamarck|Thomas Hunt Morgan
Which pores on a leaf allow gas exchange?|Stomata|Lenticels|Villi|Alveoli
What is the term for an organism's observable characteristics?|Phenotype|Genotype|Karyotype|Genome
Which relationship benefits both species involved?|Mutualism|Parasitism|Commensalism|Predation
What are the building blocks of proteins?|Amino acids|Fatty acids|Nucleotides|Monosaccharides
Which taxonomic rank sits immediately above species?|Genus|Family|Order|Class
Which group of animals includes snails and octopuses?|Molluscs|Arthropods|Cnidarians|Annelids
Which group includes jellyfish and corals?|Cnidarians|Echinoderms|Porifera|Crustaceans
What is an organism that makes its own food called?|Autotroph|Heterotroph|Saprotroph|Detritivore
How many chromosomes does a typical human body cell contain?|46|23|44|48
What is the botanical name for a seed's protective outer coat?|Testa|Cotyledon|Radicle|Endosperm
# Biology:hard
What is the synthesis of RNA from a DNA template called?|Transcription|Translation|Replication|Transduction
Which molecule brings amino acids to the ribosome?|Transfer RNA|Messenger RNA|Ribosomal RNA|Small nuclear RNA
Which stage of photosynthesis takes place in the stroma?|Calvin cycle|Light-dependent reactions|Glycolysis|Krebs cycle
In which part of the cell does glycolysis occur?|Cytoplasm|Mitochondrial matrix|Nucleus|Thylakoid
Which enzyme fixes carbon dioxide in the Calvin cycle?|RuBisCO|Amylase|Helicase|ATP synthase
Which enzyme unwinds the DNA double helix during replication?|Helicase|Ligase|Protease|Lipase
Which enzyme joins Okazaki fragments?|DNA ligase|DNA helicase|Primase|Restriction endonuclease
In which phase of mitosis do chromosomes line up at the equator?|Metaphase|Prophase|Anaphase|Telophase
Two heterozygous parents are crossed. What fraction of offspring is expected to be homozygous recessive?|One quarter|One half|Three quarters|One eighth
Which theory explains mitochondria as descendants of engulfed bacteria?|Endosymbiotic theory|Germ theory|Cell theory|Fluid mosaic theory
Which technique amplifies specific DNA sequences?|Polymerase chain reaction|Gel electrophoresis|Chromatography|Centrifugation
What is programmed cell death called?|Apoptosis|Necrosis|Mitosis|Autotrophy
Which model describes the structure of cell membranes?|Fluid mosaic model|Lock and key model|Induced fit model|Sliding filament model
Which scientist's X-ray diffraction research is most associated with the DNA image Photo 51?|Rosalind Franklin|Dorothy Hodgkin|Barbara McClintock|Lynn Margulis
What did Barbara McClintock discover in maize?|Transposable genetic elements|The double helix|Blood groups|Penicillin
Which principle gives expected genotype frequencies in a non-evolving population?|Hardy-Weinberg equilibrium|Bergmann's rule|Allen's rule|Liebig's law
Which bacteria in legume root nodules fix nitrogen?|Rhizobium|Lactobacillus|Salmonella|Streptomyces
What type of virus uses reverse transcriptase to copy its RNA into DNA?|Retrovirus|Bacteriophage T4|Adenovirus|Herpesvirus
Which phylum do starfish and sea urchins belong to?|Echinodermata|Arthropoda|Mollusca|Chordata
What are the end regions of linear chromosomes called?|Telomeres|Centromeres|Histones|Introns
Which proteins does DNA wrap around to form nucleosomes?|Histones|Actins|Collagens|Tubulins
What are non-coding segments removed from RNA during splicing called?|Introns|Exons|Codons|Operons
# Medicine & Anatomy:easy
Which organ pumps blood around the body?|Heart|Liver|Lungs|Kidney
Which organs take in oxygen when we breathe?|Lungs|Kidneys|Intestines|Spleen
Which organ controls the nervous system and thought?|Brain|Heart|Pancreas|Stomach
Which part of the body do humans use to chew food?|Teeth|Tonsils|Ribs|Sinuses
What is the liquid part of blood called?|Plasma|Lymph|Bile|Platelets
Which blood cells help fight infection?|White blood cells|Red blood cells|Platelets|Fat cells
What is the common name for the patella?|Kneecap|Collarbone|Shin|Shoulder blade
What is the common name for the clavicle?|Collarbone|Breastbone|Jawbone|Thighbone
What is the common name for the scapula?|Shoulder blade|Kneecap|Hip bone|Tailbone
What is the common name for the sternum?|Breastbone|Shinbone|Collarbone|Spine
Which bones protect the heart and lungs?|Ribs|Vertebrae|Pelvis|Skull
Which joint connects the upper arm to the forearm?|Elbow|Knee|Wrist|Shoulder
Which sense organ contains the retina?|Eye|Ear|Nose|Tongue
The cochlea is part of which sense organ?|Ear|Eye|Nose|Tongue
What hard tissue covers the crown of a tooth?|Enamel|Cartilage|Keratin|Marrow
Which mineral is especially needed for strong bones and teeth?|Calcium|Potassium|Copper|Chlorine
Which vitamin deficiency causes scurvy?|Vitamin C|Vitamin A|Vitamin D|Vitamin E
Where in the body is the femur?|Thigh|Forearm|Skull|Foot
What carries signals between the brain and the body?|Nerves|Tendons|Veins|Ligaments
Which vessels carry blood away from the heart?|Arteries|Veins|Lymph vessels|Airways
What is the normal number of chambers in the human heart?|Four|Two|Three|Five
What does a vaccine mainly train to recognise a disease?|Immune system|Digestive system|Skeletal system|Urinary system
# Medicine & Anatomy:medium
Which hormone lowers blood glucose?|Insulin|Glucagon|Adrenaline|Thyroxine
Which gland in the neck controls metabolic rate through its hormones?|Thyroid|Thymus|Pineal|Adrenal
What connects muscle to bone?|Tendon|Ligament|Cartilage|Fascia
What connects bone to bone at a joint?|Ligament|Tendon|Aponeurosis|Meniscus
What are the tiny air sacs in the lungs called?|Alveoli|Bronchi|Villi|Nephrons
What is the functional filtering unit of the kidney?|Nephron|Neuron|Alveolus|Lobule
Which organ produces bile?|Liver|Gallbladder|Pancreas|Spleen
Which organ stores bile?|Gallbladder|Liver|Appendix|Duodenum
Which part of the brain coordinates balance and fine movement?|Cerebellum|Cerebrum|Medulla|Hypothalamus
Which is the longest bone in the human body?|Femur|Tibia|Humerus|Fibula
Which blood type is often called the universal red-cell donor?|O negative|AB positive|A positive|B negative
Which protein in red blood cells binds oxygen?|Haemoglobin|Collagen|Albumin|Fibrin
Which cell fragments are central to blood clotting?|Platelets|Lymphocytes|Erythrocytes|Neutrophils
Who discovered penicillin in 1928?|Alexander Fleming|Joseph Lister|Edward Jenner|Robert Koch
Who pioneered smallpox vaccination using cowpox in 1796?|Edward Jenner|Louis Pasteur|Jonas Salk|John Snow
Who linked a London cholera outbreak to a water pump in 1854?|John Snow|Joseph Lister|Florence Nightingale|James Simpson
Which surgeon pioneered antiseptic surgery using carbolic acid?|Joseph Lister|William Harvey|Andreas Vesalius|Ignaz Semmelweis
Which physician described the circulation of the blood in 1628?|William Harvey|Galen|Hippocrates|Thomas Sydenham
What does an electrocardiogram record?|Electrical activity of the heart|Brain blood flow|Bone density|Lung volume
Where is the smallest bone in the body, the stapes?|Middle ear|Nose|Wrist|Foot
A shortage of which mineral is the most common nutritional cause of anaemia?|Iron|Calcium|Iodine|Zinc
Lack of which mineral can cause goitre?|Iodine|Iron|Sodium|Magnesium
# Medicine & Anatomy:hard
Which valve lies between the left atrium and left ventricle?|Mitral valve|Tricuspid valve|Aortic valve|Pulmonary valve
Which heart structure normally initiates each heartbeat?|Sinoatrial node|Atrioventricular node|Bundle of His|Purkinje fibres
Which vessels carry oxygen-rich blood from the lungs to the heart?|Pulmonary veins|Pulmonary arteries|Venae cavae|Coronary sinuses
Which cranial nerve carries signals for smell?|Olfactory|Optic|Vagus|Trigeminal
Which cranial nerve is the main parasympathetic supply to the thorax and abdomen?|Vagus|Facial|Accessory|Hypoglossal
Which cells in the pancreas secrete insulin?|Beta cells|Alpha cells|Delta cells|Acinar cells
Which part of the nephron is the main site of glucose reabsorption?|Proximal convoluted tubule|Loop of Henle|Collecting duct|Distal convoluted tubule
Which gland is often called the master gland?|Pituitary|Pineal|Thymus|Parathyroid
Which hormone, released by the posterior pituitary, promotes water retention?|Antidiuretic hormone|Aldosterone|Cortisol|Calcitonin
Which cells produce antibodies?|Plasma cells|Macrophages|Natural killer cells|Mast cells
Which cells resorb bone?|Osteoclasts|Osteoblasts|Chondrocytes|Fibroblasts
How many pairs of spinal nerves do humans normally have?|31|12|24|33
Which carpal bone is most commonly fractured?|Scaphoid|Lunate|Capitate|Pisiform
Which protein is the main component of the thick filaments in muscle?|Myosin|Actin|Troponin|Tropomyosin
Which part of the brain contains the primary visual cortex?|Occipital lobe|Frontal lobe|Parietal lobe|Temporal lobe
Which bone in the neck does not articulate directly with any other bone?|Hyoid|Atlas|Axis|Vomer
What is the name of the first cervical vertebra?|Atlas|Axis|Coccyx|Sacrum
Which organism causes malaria?|Plasmodium|Trypanosoma|Leishmania|Giardia
Which bacterium causes plague?|Yersinia pestis|Vibrio cholerae|Mycobacterium tuberculosis|Clostridium tetani
How many lobes does a typical human right lung have?|Three|Two|Four|Five
Which cells in the stomach secrete hydrochloric acid?|Parietal cells|Chief cells|Goblet cells|G cells
Which hormone, made mainly by the kidneys, stimulates red blood cell production?|Erythropoietin|Renin|Gastrin|Leptin
# Computing:easy
Which part of a computer displays images to the user?|Monitor|Router|Keyboard|Power supply
What is the pointer you move with a mouse called?|Cursor|Cursive|Widget|Toggle
Which of these is an input device?|Keyboard|Monitor|Speaker|Projector
Which of these is an output device?|Printer|Mouse|Microphone|Scanner
What does USB stand for?|Universal Serial Bus|United System Board|Ultra Speed Byte|Universal Software Backup
What does LAN stand for?|Local area network|Large access node|Linked application network|Long analogue number
Which number system uses only 0 and 1?|Binary|Decimal|Hexadecimal|Octal
What does WWW stand for?|World Wide Web|World Web Window|Wide World Wire|Web Work Wide
Which company created the Windows operating system?|Microsoft|Apple|IBM|Intel
Which company makes the iPhone?|Apple|Samsung|Nokia|Sony
What is Linux?|An operating system kernel|A web browser|A search engine|A spreadsheet
Which of these is a web browser?|Firefox|Photoshop|Excel|BIOS
What is malicious software commonly called?|Malware|Firmware|Shareware|Freeware
What does a firewall primarily filter?|Network traffic|Printer ink|Screen glare|Keyboard input
Which language is mainly used to structure web pages?|HTML|SQL|SMTP|BASIC
Which storage device has no moving parts?|Solid-state drive|Hard disk drive|DVD drive|Tape drive
What is an error in a program commonly called?|Bug|Byte|Patch|Cookie
What does PDF stand for?|Portable Document Format|Printed Data File|Public Display Form|Program Document Folder
Which key combination commonly copies on Windows?|Ctrl+C|Ctrl+V|Ctrl+X|Ctrl+Z
What name is given to the physical parts of a computer?|Hardware|Software|Firmware|Middleware
What small files do websites store in a browser to remember visitors?|Cookies|Crumbs|Macros|Daemons
What is the trick of using fake emails to steal passwords called?|Phishing|Spooling|Caching|Pinging
# Computing:medium
What does URL stand for?|Uniform Resource Locator|Universal Routing Link|User Reference List|Unified Remote Login
Which device forwards traffic between a home network and the internet?|Router|Scanner|Plotter|Webcam
What does SQL primarily work with?|Relational databases|Vector graphics|Audio signals|Device drivers
What is the decimal value of binary 1010?|10|8|12|5
What is the decimal value of hexadecimal FF?|255|256|128|1515
What is the decimal value of binary 111?|7|3|111|8
Which data structure works on first in, first out?|Queue|Stack|Tree|Set
Which port does HTTPS use by default?|443|80|22|25
Which port does SSH use by default?|22|21|23|53
Who created the Linux kernel?|Linus Torvalds|Richard Stallman|Dennis Ritchie|Ken Thompson
Who is often described as the first computer programmer for her notes on the Analytical Engine?|Ada Lovelace|Grace Hopper|Charles Babbage|Joan Clarke
Which program translates a whole source program into machine code before running?|Compiler|Interpreter|Debugger|Linker
Which tool created by Linus Torvalds tracks source code changes?|Git|Make|Docker|Apache
Which memory loses its contents when power is removed?|Volatile memory|Read-only memory|Flash memory|Magnetic storage
What does GPU stand for?|Graphics processing unit|General purpose utility|Graphical program user|Global processor unit
What is a small, fast memory close to the processor called?|Cache|Swap|Archive|Spool
Which language was created by Guido van Rossum?|Python|Ruby|Perl|Java
What does an operating system's scheduler allocate?|Processor time|Screen colours|Domain names|Electric current
What is encryption's reverse process called?|Decryption|Hashing|Compression|Salting
Which protocol is used to send email between servers?|SMTP|FTP|SNMP|NTP
How many bytes are in one kibibyte?|1,024|1,000|512|2,048
What kind of address is 192.168.1.1?|A private IPv4 address|An IPv6 address|A MAC address|A public DNS name
# Computing:hard
What is the worst-case time complexity of binary search on a sorted array?|O(log n)|O(n)|O(n log n)|O(1)
What is the worst-case time complexity of quicksort?|O(n squared)|O(n log n)|O(n)|O(log n)
What is the worst-case time complexity of merge sort?|O(n log n)|O(n squared)|O(n)|O(2 to the n)
Which complexity class is defined as the decision problems a deterministic machine solves in polynomial time?|P|NP|EXPTIME|PSPACE
Which algorithm finds shortest paths between every pair of vertices by allowing one more intermediate vertex at each step?|Floyd–Warshall|Dijkstra|Prim|Kruskal
Which algorithm builds optimal prefix codes from symbol frequencies?|Huffman coding|Run-length encoding|Lempel-Ziv|Delta encoding
Who is credited with the relational model of databases?|Edgar F. Codd|Charles Bachman|Jim Gray|Larry Ellison
In ACID transactions, what does the I stand for?|Isolation|Integrity|Indexing|Idempotence
What is the condition in which processes wait on each other forever?|Deadlock|Starvation|Thrashing|Race condition
Which system behaviour is excessive paging that stalls useful work?|Thrashing|Deadlock|Spooling|Fragmentation
Which public-key cryptosystem relies on the difficulty of factoring large numbers?|RSA|AES|Diffie-Hellman|Elliptic curve
Which symmetric cipher was standardised by NIST in 2001?|AES|DES|RC4|RSA
Which transport protocol uses a three-way handshake?|TCP|UDP|ICMP|ARP
Which protocol automatically assigns IP addresses to devices on a network?|DHCP|DNS|ARP|ICMP
How many bits long is an IPv6 address?|128|32|64|256
What is the two's complement 8-bit representation of -1?|11111111|10000001|11111110|10000000
Which language did Dennis Ritchie develop at Bell Labs?|C|Fortran|Pascal|COBOL
Who developed the A-0 system, an early compiler, in the 1950s?|Grace Hopper|Ada Lovelace|Jean Bartik|Barbara Liskov
Which self-balancing binary search tree was described by Adelson-Velsky and Landis?|AVL tree|B-tree|Splay tree|Trie
Which theorem says a distributed store cannot guarantee consistency, availability and partition tolerance at once?|CAP theorem|Bayes' theorem|Master theorem|Nyquist theorem
Which data structure gives expected constant-time lookup by key?|Hash table|Binary search tree|Linked list|Heap
Which HTTP status code means a gateway received an invalid response from an upstream server?|502|503|504|500
"""

QUESTIONS = parse(_DATA) + (parse(superquiz_specialist_humanities.DATA)
                             + parse(superquiz_specialist_culture.DATA) + parse(superquiz_specialist_sport.DATA))
