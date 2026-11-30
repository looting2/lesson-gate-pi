"""Starter questions for the Time & Measurement mission (Common Core Grade 3, Measurement and Data: 3.MD).

Pure data and arithmetic: no web or database code. Lesson Gate adds these once, as approved questions, the first
time it starts with this mission; parents can retire, edit or add to them (or ask Claude for more) like any other.
Every answer is worked out here from the numbers, and questions with a picture are checked against the picture.
"""

TIME = "3.MD.A.1 Tell and write time to the nearest minute; solve elapsed-time problems"
VOLUME_MASS = "3.MD.A.2 Measure and estimate liquid volumes and masses (liters, grams, kilograms)"
GRAPHS = "3.MD.B.3 Picture graphs and bar graphs"
AREA = "3.MD.C.6 Measure area by counting unit squares"
PERIMETER = "3.MD.D.8 Perimeter of polygons"
MONEY = "2.MD.C.8 Money: coins and bills (review)"


def clock(hour: int, minute: int) -> str:
    return f"{hour}:{minute:02d}"


def add_minutes(hour: int, minute: int, minutes: int) -> tuple:
    total = (hour % 12) * 60 + minute + minutes
    return (total // 60) % 12 or 12, total % 60


def money(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02d}" if cents >= 100 else f"{cents}¢"


def questions() -> list:
    out = []

    # Telling time from a clock, to the minute (typed and multiple choice)
    for hour, minute in ((3, 45), (7, 10), (11, 25), (1, 52), (9, 7), (5, 38), (12, 15), (6, 50), (2, 33), (10, 4)):
        out.append({"qtype": "entry", "prompt": "What time does the clock show?", "answer": clock(hour, minute),
                    "visual": {"type": "clock", "hour": hour, "minute": minute}, "standard": TIME,
                    "hint": "The short hand points to the hour. Count the minutes by 5s on the long hand, then by 1s.",
                    "explanation": f"The clock shows {clock(hour, minute)}."})
    for hour, minute, wrong in ((4, 20, ["5:20", "4:04", "4:25"]), (8, 55, ["9:55", "8:11", "8:50"]),
                                (2, 5, ["1:05", "2:01", "2:10"])):
        out.append({"qtype": "choice", "prompt": "Which time does the clock show?", "answer": clock(hour, minute),
                    "wrong_choices": "\n".join(wrong), "visual": {"type": "clock", "hour": hour, "minute": minute},
                    "standard": TIME, "hint": "Which hand is short? That one tells the hour.",
                    "explanation": f"The short hand shows {hour} and the long hand shows {minute} minutes."})

    # Setting the clock
    for hour, minute in ((4, 35), (9, 50), (1, 15), (6, 25), (11, 40), (3, 5)):
        out.append({"qtype": "set_clock", "prompt": f"Show {clock(hour, minute)} on the clock.",
                    "answer": clock(hour, minute), "standard": TIME,
                    "hint": "Move the short hand to the hour, then the long hand to the minutes.",
                    "explanation": f"At {clock(hour, minute)} the long hand points to {minute // 5 or 12}."})

    # Elapsed time
    trips = (("Soccer practice", 3, 15, 45), ("The movie", 2, 30, 50), ("Swim class", 10, 40, 35),
             ("The bus ride", 8, 5, 25), ("Art club", 4, 20, 55), ("The library visit", 1, 45, 30))
    for what, hour, minute, minutes in trips:
        end = add_minutes(hour, minute, minutes)
        out.append({"qtype": "entry", "standard": TIME, "answer": clock(*end),
                    "prompt": f"{what} starts at {clock(hour, minute)} and lasts {minutes} minutes. What time does it end?",
                    "hint": "Count on from the start time: first to the next hour, then the rest.",
                    "explanation": f"{clock(hour, minute)} plus {minutes} minutes is {clock(*end)}."})
    spans = (("Lunch", 11, 30, 12, 5), ("Recess", 10, 15, 10, 40), ("The bake sale", 2, 10, 3, 0),
             ("Reading time", 7, 25, 7, 55), ("The puppet show", 5, 40, 6, 20), ("Homework", 4, 5, 4, 50))
    for what, h1, m1, h2, m2 in spans:
        minutes = ((h2 % 12) * 60 + m2) - ((h1 % 12) * 60 + m1)
        out.append({"qtype": "entry", "standard": TIME, "answer": str(minutes),
                    "prompt": f"{what} starts at {clock(h1, m1)} and ends at {clock(h2, m2)}. How many minutes long is it?",
                    "hint": "Count the minutes from the start time to the end time. A number line can help.",
                    "explanation": f"From {clock(h1, m1)} to {clock(h2, m2)} is {minutes} minutes."})

    # Liquid volume and mass: units and one-step problems
    units = (("how much water a bathtub holds", "liters", ["milliliters", "grams", "kilograms"]),
             ("a spoonful of medicine", "milliliters", ["liters", "kilograms", "grams"]),
             ("the mass of a paper clip", "grams", ["kilograms", "liters", "milliliters"]),
             ("the mass of a bicycle", "kilograms", ["grams", "liters", "milliliters"]),
             ("how much juice is in a small glass", "milliliters", ["liters", "grams", "kilograms"]),
             ("the mass of a watermelon", "kilograms", ["grams", "milliliters", "liters"]))
    for thing, answer, wrong in units:
        out.append({"qtype": "choice", "prompt": f"Which unit is best for measuring {thing}?", "answer": answer,
                    "wrong_choices": "\n".join(wrong), "standard": VOLUME_MASS,
                    "hint": "Liters and milliliters measure liquids. Grams and kilograms measure how heavy something is.",
                    "explanation": f"We measure {thing} in {answer}."})
    problems = (("A jug holds 4 liters of water. How many liters do 3 jugs hold?", 12),
                ("A fish tank had 20 liters of water. 7 liters leaked out. How many liters are left?", 13),
                ("A bag of apples has a mass of 2 kilograms. What is the mass of 5 bags?", 10),
                ("A dog has a mass of 18 kilograms. A cat has a mass of 5 kilograms. How many kilograms heavier is the dog?", 13),
                ("Mom poured 24 liters of water equally into 4 buckets. How many liters are in each bucket?", 6),
                ("A box of crayons has a mass of 45 grams. A box of markers has a mass of 30 grams. "
                 "What is their total mass in grams?", 75))
    for prompt, answer in problems:
        out.append({"qtype": "entry", "prompt": prompt, "answer": str(answer), "standard": VOLUME_MASS,
                    "hint": "Decide if you need to add, subtract, multiply or divide.",
                    "explanation": f"The answer is {answer}."})

    # Area and perimeter on a grid
    shapes = (([[0, 0, 4, 3]], "area"), ([[0, 0, 5, 2]], "area"), ([[0, 0, 6, 3]], "area"),
              ([[0, 0, 4, 2], [0, 2, 2, 3]], "area"), ([[0, 0, 3, 3]], "perimeter"), ([[0, 0, 5, 2]], "perimeter"),
              ([[0, 0, 6, 4]], "perimeter"), ([[0, 0, 4, 2], [0, 2, 2, 2]], "perimeter"))
    for rects, kind in shapes:
        cells = {(x + i, y + j) for x, y, w, h in rects for i in range(w) for j in range(h)}
        if kind == "area":
            answer = len(cells)
            prompt = "What is the area of the shape? Each square is 1 square unit."
            hint, standard = "Count all the squares inside the shape.", AREA
        else:
            answer = sum(1 for x, y in cells for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if n not in cells)
            prompt = "What is the perimeter of the shape? Each side of a square is 1 unit."
            hint, standard = "Walk around the outside of the shape and count every side.", PERIMETER
        out.append({"qtype": "entry", "prompt": prompt, "answer": str(answer), "standard": standard,
                    "visual": {"type": kind, "rects": rects, "labels": kind == "perimeter"}, "hint": hint,
                    "explanation": f"The {kind} is {answer}."})

    # Reading a bar graph
    fruit = [{"label": "Apples", "value": 6}, {"label": "Bananas", "value": 9},
             {"label": "Grapes", "value": 4}, {"label": "Pears", "value": 2}]
    graph = {"type": "bar_graph", "style": "bar", "scale": 1, "title": "Favorite Fruit", "categories": fruit}
    for item in fruit[:3]:
        out.append({"qtype": "entry", "prompt": f"How many students chose {item['label'].lower()}?",
                    "answer": str(item["value"]), "visual": graph, "standard": GRAPHS,
                    "hint": "Find the bar, then look across to the number.",
                    "explanation": f"The {item['label'].lower()} bar reaches {item['value']}."})
    out.append({"qtype": "entry", "prompt": "How many more students chose bananas than apples?", "answer": "3",
                "visual": graph, "standard": GRAPHS, "hint": "Subtract: bananas minus apples.",
                "explanation": "9 - 6 = 3."})
    out.append({"qtype": "choice", "prompt": "Which fruit did the most students choose?", "answer": "Bananas",
                "wrong_choices": "Apples\nGrapes\nPears", "visual": graph, "standard": GRAPHS,
                "hint": "Look for the tallest bar.", "explanation": "The bananas bar is the tallest."})

    # Money (review)
    for coins, bills in (({"quarter": 2, "dime": 1, "penny": 3}, {}), ({"quarter": 3, "nickel": 1}, {}),
                         ({"dime": 4, "nickel": 2, "penny": 1}, {}), ({"quarter": 1, "dime": 2}, {"one": 1}),
                         ({"quarter": 4, "penny": 6}, {"one": 2})):
        cents = (coins.get("quarter", 0) * 25 + coins.get("dime", 0) * 10 + coins.get("nickel", 0) * 5
                 + coins.get("penny", 0) + bills.get("one", 0) * 100)
        out.append({"qtype": "entry", "prompt": "How much money is shown?", "answer": money(cents),
                    "visual": {"type": "money", "coins": coins, "bills": bills}, "standard": MONEY,
                    "hint": "Start with the bills and the biggest coins, then count on.",
                    "explanation": f"Altogether that is {money(cents)}."})
    return out
