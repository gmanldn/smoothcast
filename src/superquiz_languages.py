"""Original offline vocabulary drills. Each row follows the English semantic groups.
Single words only: no implied grammar, gender agreement or machine-translated prose.
"""
from __future__ import annotations

import random

ENGLISH = ("cat dog bird fish | milk water bread rice | apple banana lemon grape | "
           "sun moon star sky | tree flower leaf forest | hand foot eye nose | "
           "book pen chair table | sea river mountain island | door window house garden")

WORDS = {
    "French": "chat chien oiseau poisson | lait eau pain riz | pomme banane citron raisin | soleil lune étoile ciel | arbre fleur feuille forêt | main pied œil nez | livre stylo chaise table | mer rivière montagne île | porte fenêtre maison jardin",
    "Spanish": "gato perro pájaro pez | leche agua pan arroz | manzana plátano limón uva | sol luna estrella cielo | árbol flor hoja bosque | mano pie ojo nariz | libro bolígrafo silla mesa | mar río montaña isla | puerta ventana casa jardín",
    "Italian": "gatto cane uccello pesce | latte acqua pane riso | mela banana limone uva | sole luna stella cielo | albero fiore foglia foresta | mano piede occhio naso | libro penna sedia tavolo | mare fiume montagna isola | porta finestra casa giardino",
    "Portuguese": "gato cão pássaro peixe | leite água pão arroz | maçã banana limão uva | sol lua estrela céu | árvore flor folha floresta | mão pé olho nariz | livro caneta cadeira mesa | mar rio montanha ilha | porta janela casa jardim",
    "German": "Katze Hund Vogel Fisch | Milch Wasser Brot Reis | Apfel Banane Zitrone Traube | Sonne Mond Stern Himmel | Baum Blume Blatt Wald | Hand Fuß Auge Nase | Buch Stift Stuhl Tisch | Meer Fluss Berg Insel | Tür Fenster Haus Garten",
    "Dutch": "kat hond vogel vis | melk water brood rijst | appel banaan citroen druif | zon maan ster hemel | boom bloem blad bos | hand voet oog neus | boek pen stoel tafel | zee rivier berg eiland | deur raam huis tuin",
    "Polish": "kot pies ptak ryba | mleko woda chleb ryż | jabłko banan cytryna winogrono | słońce księżyc gwiazda niebo | drzewo kwiat liść las | ręka stopa oko nos | książka długopis krzesło stół | morze rzeka góra wyspa | drzwi okno dom ogród",
    "Turkish": "kedi köpek kuş balık | süt su ekmek pirinç | elma muz limon üzüm | güneş ay yıldız gökyüzü | ağaç çiçek yaprak orman | el ayak göz burun | kitap kalem sandalye masa | deniz nehir dağ ada | kapı pencere ev bahçe",
    "Swahili": "paka mbwa ndege samaki | maziwa maji mkate mchele | tufaha ndizi limau zabibu | jua mwezi nyota anga | mti ua jani msitu | mkono mguu jicho pua | kitabu kalamu kiti meza | bahari mto mlima kisiwa | mlango dirisha nyumba bustani",
    "Indonesian": "kucing anjing burung ikan | susu air roti beras | apel pisang lemon anggur | matahari bulan bintang langit | pohon bunga daun hutan | tangan kaki mata hidung | buku pena kursi meja | laut sungai gunung pulau | pintu jendela rumah taman",
    "Japanese": "猫 犬 鳥 魚 | 牛乳 水 パン 米 | りんご バナナ レモン ぶどう | 太陽 月 星 空 | 木 花 葉 森 | 手 足 目 鼻 | 本 ペン 椅子 テーブル | 海 川 山 島 | ドア 窓 家 庭",
    "Mandarin": "猫 狗 鸟 鱼 | 牛奶 水 面包 大米 | 苹果 香蕉 柠檬 葡萄 | 太阳 月亮 星星 天空 | 树 花 叶子 森林 | 手 脚 眼睛 鼻子 | 书 笔 椅子 桌子 | 海 河 山 岛 | 门 窗户 房子 花园",
    "Korean": "고양이 개 새 물고기 | 우유 물 빵 쌀 | 사과 바나나 레몬 포도 | 태양 달 별 하늘 | 나무 꽃 잎 숲 | 손 발 눈 코 | 책 펜 의자 탁자 | 바다 강 산 섬 | 문 창문 집 정원",
    "Hindi": "बिल्ली कुत्ता पक्षी मछली | दूध पानी रोटी चावल | सेब केला नींबू अंगूर | सूरज चाँद तारा आसमान | पेड़ फूल पत्ता जंगल | हाथ पैर आँख नाक | किताब कलम कुर्सी मेज़ | समुद्र नदी पहाड़ द्वीप | दरवाज़ा खिड़की घर बगीचा",
    "Arabic": "قطة كلب طائر سمكة | حليب ماء خبز أرز | تفاحة موزة ليمونة عنب | شمس قمر نجمة سماء | شجرة زهرة ورقة غابة | يد قدم عين أنف | كتاب قلم كرسي طاولة | بحر نهر جبل جزيرة | باب نافذة بيت حديقة",
    "Greek": "γάτα σκύλος πουλί ψάρι | γάλα νερό ψωμί ρύζι | μήλο μπανάνα λεμόνι σταφύλι | ήλιος φεγγάρι αστέρι ουρανός | δέντρο λουλούδι φύλλο δάσος | χέρι πόδι μάτι μύτη | βιβλίο στυλό καρέκλα τραπέζι | θάλασσα ποτάμι βουνό νησί | πόρτα παράθυρο σπίτι κήπος",
}


# Server-side only. Sending the English index word could reveal an answer.
CONCEPT = {}


def _card(language, meaning, level, prompt, choices, explanation):
    CONCEPT[prompt] = meaning
    return {"category": language, "difficulty": level, "question": prompt,
            "answer": choices[0], "incorrect_answers": choices[1:], "explanation": explanation}


def _cards():
    for language, row in WORDS.items():
        for meanings, terms in zip(ENGLISH.split("|"), row.split("|"), strict=True):
            english, local = meanings.split(), terms.split()
            for i, (meaning, term) in enumerate(zip(english, local, strict=True)):
                en, native = english[i:] + english[:i], local[i:] + local[:i]
                reveal = f"“{term}” means “{meaning}” in {language}."
                yield _card(language, meaning, "easy", f"In {language}, what does “{term}” mean?", en, reveal)
                yield _card(language, meaning, "medium", f"How do you write “{meaning}” in {language}?", native, reveal)
                # Equal use of each candidate in each position removes frequency clues.
                pairs = [f"{en[a]} and {en[b]}" for a, b in ((0, 1), (0, 3), (2, 1), (2, 3))]
                yield _card(language, meaning, "hard", f"Translate these {language} words in order: “{term}” then “{native[1]}”.",
                           pairs, f"{reveal} “{native[1]}” means “{en[1]}”.")


QUESTIONS = list(_cards())


def extra(language, count, difficulty=None, rng=None):
    """Translate a set, crossing off known meanings. No permutation-only variants."""
    sizes = {"easy": 3, "medium": 4, "hard": 5}
    if difficulty and difficulty not in sizes:
        return
    rng = rng or random.SystemRandom()
    terms = WORDS[language].replace("|", "").split()
    english = ENGLISH.replace("|", "").split()
    for i in range(count):
        level = difficulty or ("easy", "medium", "hard")[i % 3]
        target = rng.randrange(len(terms))
        # Keep the other three in this semantic group as plausible alternatives.
        group = range(target // 4 * 4, target // 4 * 4 + 4)
        rest = rng.sample([j for j in range(len(terms)) if j not in group], sizes[level] - 1)
        indices = sorted([target, *rest], key=terms.__getitem__)
        words = ", ".join(terms[j] for j in indices)
        given = ", ".join(sorted(english[j] for j in rest))
        yield {
            "category": language, "difficulty": level,
            "question": f"{language} · {words}. English in no particular order: {given}. Which English word is missing?",
            "answer": english[target],
            "incorrect_answers": [english[j] for j in group if j != target],
            "explanation": " · ".join(f"{terms[j]} = {english[j]}" for j in indices),
        }
