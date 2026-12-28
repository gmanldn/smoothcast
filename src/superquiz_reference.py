"""Factual offline reference decks for SuperQuiz: chemical elements and world capitals (#9870). Data only.

Licensing: every prompt and explanation is written for SmoothCast (same licence as the
project). Element names, symbols, atomic numbers and capital names are plain facts; no
third-party prose, question bank or database extract is copied. To check them, see IUPAC
(https://iupac.org/what-we-do/periodic-table-of-elements/) and the UN geographical names
group (https://unstats.un.org/unsd/ungegn/). Countries with more than one, a disputed or a
moving capital are left out, as are capitals that name their own country.
"""
from __future__ import annotations

ELEMENTS = "Chemical Elements"
CAPITALS = "World Capitals"

# In atomic-number order, ``symbol:name``.
_TABLE = """
H:hydrogen He:helium Li:lithium Be:beryllium B:boron C:carbon N:nitrogen O:oxygen F:fluorine Ne:neon
Na:sodium Mg:magnesium Al:aluminium Si:silicon P:phosphorus S:sulfur Cl:chlorine Ar:argon K:potassium
Ca:calcium Sc:scandium Ti:titanium V:vanadium Cr:chromium Mn:manganese Fe:iron Co:cobalt Ni:nickel
Cu:copper Zn:zinc Ga:gallium Ge:germanium As:arsenic Se:selenium Br:bromine Kr:krypton Rb:rubidium
Sr:strontium Y:yttrium Zr:zirconium Nb:niobium Mo:molybdenum Tc:technetium Ru:ruthenium Rh:rhodium
Pd:palladium Ag:silver Cd:cadmium In:indium Sn:tin Sb:antimony Te:tellurium I:iodine Xe:xenon
Cs:caesium Ba:barium La:lanthanum Ce:cerium Pr:praseodymium Nd:neodymium Pm:promethium Sm:samarium
Eu:europium Gd:gadolinium Tb:terbium Dy:dysprosium Ho:holmium Er:erbium Tm:thulium Yb:ytterbium
Lu:lutetium Hf:hafnium Ta:tantalum W:tungsten Re:rhenium Os:osmium Ir:iridium Pt:platinum Au:gold
Hg:mercury Tl:thallium Pb:lead Bi:bismuth Po:polonium At:astatine Rn:radon Fr:francium Ra:radium
Ac:actinium Th:thorium Pa:protactinium U:uranium Np:neptunium Pu:plutonium Am:americium Cm:curium
Bk:berkelium Cf:californium Es:einsteinium Fm:fermium Md:mendelevium No:nobelium Lr:lawrencium
Rf:rutherfordium Db:dubnium Sg:seaborgium Bh:bohrium Hs:hassium Mt:meitnerium Ds:darmstadtium
Rg:roentgenium Cn:copernicium Nh:nihonium Fl:flerovium Mc:moscovium Lv:livermorium Ts:tennessine
Og:oganesson
"""
# Editorial bands: everyday elements, then school chemistry; everything else is hard.
_EASY = frozenset("H He C N O Na Al Fe Cu Zn Ag Au Ca Ne".split())
_MEDIUM = frozenset("Li Be B F Mg Si P S Cl Ar K Ti Cr Mn Co Ni Br Kr Sn I Xe Ba W Pt Hg Pb U Pu Ra Rn".split())
_ASKED_ELSEWHERE = frozenset({("symbol", "potassium")})   # the catalogue asks it in other words

# ``# Region:level`` blocks of ``Country=Capital``; wrong answers come from the same region.
_PLACES = """
# Europe:easy
the United Kingdom=London
Greece=Athens
Austria=Vienna
Russia=Moscow
Poland=Warsaw
# Europe:medium
Sweden=Stockholm
Denmark=Copenhagen
Finland=Helsinki
Belgium=Brussels
Hungary=Budapest
Czechia=Prague
Romania=Bucharest
Ukraine=Kyiv
Croatia=Zagreb
Serbia=Belgrade
Bulgaria=Sofia
# Europe:hard
Slovakia=Bratislava
Slovenia=Ljubljana
Estonia=Tallinn
Latvia=Riga
Lithuania=Vilnius
Belarus=Minsk
Moldova=Chișinău
Albania=Tirana
North Macedonia=Skopje
Bosnia and Herzegovina=Sarajevo
Montenegro=Podgorica
Cyprus=Nicosia
Malta=Valletta
Liechtenstein=Vaduz
# Asia:easy
China=Beijing
India=New Delhi
Thailand=Bangkok
# Asia:medium
South Korea=Seoul
North Korea=Pyongyang
Vietnam=Hanoi
the Philippines=Manila
Pakistan=Islamabad
Iran=Tehran
Iraq=Baghdad
Saudi Arabia=Riyadh
Turkey=Ankara
Afghanistan=Kabul
Nepal=Kathmandu
Bangladesh=Dhaka
Lebanon=Beirut
Syria=Damascus
Jordan=Amman
Qatar=Doha
# Asia:hard
Cambodia=Phnom Penh
Laos=Vientiane
Myanmar=Naypyidaw
Brunei=Bandar Seri Begawan
Timor-Leste=Dili
the Maldives=Malé
Oman=Muscat
Bahrain=Manama
the United Arab Emirates=Abu Dhabi
Armenia=Yerevan
Azerbaijan=Baku
Georgia=Tbilisi
Kazakhstan=Astana
Uzbekistan=Tashkent
Turkmenistan=Ashgabat
Kyrgyzstan=Bishkek
Tajikistan=Dushanbe
# Africa:easy
Egypt=Cairo
Kenya=Nairobi
# Africa:medium
Morocco=Rabat
Ethiopia=Addis Ababa
Ghana=Accra
Nigeria=Abuja
Senegal=Dakar
Libya=Tripoli
Uganda=Kampala
Zimbabwe=Harare
Zambia=Lusaka
Angola=Luanda
Somalia=Mogadishu
# Africa:hard
Mali=Bamako
Niger=Niamey
Chad=N'Djamena
Cameroon=Yaoundé
Gabon=Libreville
the Democratic Republic of the Congo=Kinshasa
the Central African Republic=Bangui
Rwanda=Kigali
Malawi=Lilongwe
Mozambique=Maputo
Namibia=Windhoek
Botswana=Gaborone
Lesotho=Maseru
Madagascar=Antananarivo
Mauritius=Port Louis
the Seychelles=Victoria
the Comoros=Moroni
Cape Verde=Praia
the Gambia=Banjul
Guinea=Conakry
Sierra Leone=Freetown
Liberia=Monrovia
Togo=Lomé
Mauritania=Nouakchott
Eritrea=Asmara
South Sudan=Juba
# Americas:easy
the United States=Washington, D.C.
Cuba=Havana
Argentina=Buenos Aires
# Americas:medium
Chile=Santiago
Peru=Lima
Colombia=Bogotá
Venezuela=Caracas
Ecuador=Quito
Uruguay=Montevideo
Jamaica=Kingston
# Americas:hard
Paraguay=Asunción
Guyana=Georgetown
Suriname=Paramaribo
Costa Rica=San José
Nicaragua=Managua
Honduras=Tegucigalpa
Belize=Belmopan
Haiti=Port-au-Prince
the Dominican Republic=Santo Domingo
the Bahamas=Nassau
Barbados=Bridgetown
Trinidad and Tobago=Port of Spain
Saint Lucia=Castries
Grenada=St George's
Antigua and Barbuda=St John's
Dominica=Roseau
Saint Kitts and Nevis=Basseterre
Saint Vincent and the Grenadines=Kingstown
# Oceania:medium
Fiji=Suva
Papua New Guinea=Port Moresby
Samoa=Apia
# Oceania:hard
Tonga=Nukuʻalofa
Vanuatu=Port Vila
the Solomon Islands=Honiara
Kiribati=South Tarawa
Tuvalu=Funafuti
the Marshall Islands=Majuro
Micronesia=Palikir
Palau=Ngerulmud
"""


def _question(category: str, level: str, prompt: str, answer: str, wrong: list[str],
              explanation: str) -> dict[str, object]:
    return {"question": prompt, "answer": answer, "incorrect_answers": wrong,
            "category": category, "difficulty": level, "explanation": explanation}


def _elements() -> list[dict[str, object]]:
    table = [entry.split(":") for entry in _TABLE.split()]
    made = []
    for number, (symbol, name) in enumerate(table, 1):
        level = "easy" if symbol in _EASY else "medium" if symbol in _MEDIUM else "hard"
        fact = f"{name.capitalize()} ({symbol}) is element {number}."
        if ("symbol", name) not in _ASKED_ELSEWHERE:
            # Look-alikes first (same initial), then neighbours in the table.
            others = sorted((n for n in range(1, len(table) + 1) if n != number),
                            key=lambda n: (table[n - 1][0][0] != symbol[0], abs(n - number), n))
            made.append(_question(ELEMENTS, level, f"What is the chemical symbol for {name}?", symbol,
                                  [table[n - 1][0] for n in others[:3]], fact))
        # The answer's place among the four numbers varies, so it cannot be guessed from the spread.
        offsets = ((1, 2, 3), (-1, 1, 2), (-2, -1, 1), (-3, -2, -1))[number % 4]
        near = [number + d for d in offsets if number + d >= 1]
        near += [number + d for d in (4, 5, 6)][:3 - len(near)]
        made.append(_question(ELEMENTS, level, f"What is the atomic number of {name}?", str(number),
                              [str(n) for n in near], fact))
    return made


def _capitals() -> list[dict[str, object]]:
    regions: dict[str, list[tuple[str, str, str]]] = {}
    region = level = ""
    for line in _PLACES.splitlines():
        if line.startswith("#"):
            region, _, level = line[1:].strip().partition(":")
        elif line:
            country, capital = line.split("=")
            regions.setdefault(region, []).append((country, capital, level))
    made = []
    for places in regions.values():
        step = max(1, len(places) // 4)
        for index, (country, capital, level) in enumerate(places):
            wrong = [places[(index + k * step) % len(places)][1] for k in (1, 2, 3)]
            subject = country[0].upper() + country[1:]
            made.append(_question(CAPITALS, level, f"What is the capital of {country}?", capital, wrong,
                                  f"{subject}: the capital is {capital}."))
    return made


QUESTIONS = tuple(_elements() + _capitals())
