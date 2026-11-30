"""Word of the day: useful 3rd-grade vocabulary (the kind of words found across many books and subjects), each
with a kid-friendly meaning and an example sentence. Pure data, written for Lesson Gate.

One word a day in a fixed order, so every word comes round before any repeats. word_for(day) picks it.
"""
from datetime import date

WORDS = [
    ("curious", "wanting to know or learn about something", "The curious puppy sniffed every box in the garage."),
    ("enormous", "very, very big", "An enormous whale swam right under the boat."),
    ("fragile", "easy to break", "Carry the eggs gently because they are fragile."),
    ("gather", "to bring things or people together in one place", "We gather leaves into a big pile every fall."),
    ("investigate", "to look closely to find out the facts", "The class will investigate why the plant stopped growing."),
    ("predict", "to say what you think will happen next", "Can you predict how the story will end?"),
    ("cautious", "careful to stay away from danger", "Be cautious when you cross the busy street."),
    ("brilliant", "very bright, or very clever", "She had a brilliant idea for the science fair."),
    ("ancient", "very, very old", "We saw ancient pots that were thousands of years old."),
    ("delicate", "soft, thin or easily hurt", "The butterfly has delicate wings."),
    ("observe", "to watch carefully", "Observe the ants and draw what they do."),
    ("compare", "to look at how things are alike and different", "Compare the two rocks. Which one is heavier?"),
    ("generous", "happy to share or give", "It was generous of Max to share his snack."),
    ("exhausted", "very, very tired", "After the long hike we were exhausted."),
    ("furious", "very angry", "The cat was furious when it got wet."),
    ("journey", "a trip from one place to another", "The journey to Grandma's house takes three hours."),
    ("rapid", "very fast", "The rapid river rushed over the rocks."),
    ("shelter", "a place that keeps you safe from weather or danger", "The birds found shelter in the barn during the storm."),
    ("examine", "to look at something very carefully", "The doctor will examine your sore arm."),
    ("estimate", "to make a careful guess about an amount", "Estimate how many beans are in the jar."),
    ("protect", "to keep safe from harm", "A helmet helps protect your head."),
    ("migrate", "to move from one place to another when the seasons change", "Many birds migrate south for the winter."),
    ("drowsy", "sleepy", "The warm blanket made me feel drowsy."),
    ("timid", "shy and easily scared", "The timid kitten hid under the bed."),
    ("vanish", "to disappear suddenly", "The magician made the coin vanish."),
    ("seldom", "not often", "It seldom snows where my cousin lives."),
    ("unique", "the only one like it", "Every snowflake is unique."),
    ("habitat", "the natural home of a plant or animal", "A pond is the habitat of many frogs."),
    ("cooperate", "to work together", "If we cooperate, we can finish the puzzle faster."),
    ("conclude", "to decide something after thinking about the facts", "From the tracks, we conclude a deer walked here."),
    ("eager", "wanting very much to do something", "Lila was eager to open her birthday present."),
    ("feeble", "weak", "The baby bird gave a feeble chirp."),
    ("glimpse", "a quick look", "I caught a glimpse of a fox in the woods."),
    ("hesitate", "to stop for a moment before doing something", "Don't hesitate to ask a question."),
    ("identical", "exactly the same", "The twins wore identical shirts."),
    ("ordinary", "normal, not special", "It started as an ordinary day at school."),
    ("pattern", "something that repeats in a certain way", "Red, blue, red, blue is a pattern."),
    ("recall", "to remember", "Can you recall what you ate for breakfast?"),
    ("solution", "the answer to a problem", "We found a solution to the leaky faucet."),
    ("abundant", "more than enough; plenty", "Apples are abundant in the orchard in the fall."),
    ("boast", "to talk too proudly about yourself", "He likes to boast about how fast he can run."),
    ("clever", "quick to understand and learn", "The clever crow used a stick to reach the food."),
    ("dazzling", "so bright it is hard to look at", "The fireworks were dazzling."),
    ("evidence", "facts or clues that show something is true", "Muddy footprints were evidence that the dog came inside."),
    ("frigid", "very cold", "The frigid wind made our noses red."),
    ("grateful", "thankful", "I am grateful for my friends."),
    ("humble", "not proud or bragging", "Even after winning, she stayed humble."),
    ("imitate", "to copy how someone acts or sounds", "The parrot can imitate my voice."),
    ("loyal", "always there for a friend", "My dog is a loyal friend."),
    ("massive", "very large and heavy", "A massive rock blocked the trail."),
]


def word_for(day: str) -> dict:
    """The word of the day for an ISO date."""
    index = date.fromisoformat(day).toordinal() % len(WORDS)
    word, meaning, sentence = WORDS[index]
    return {"word": word, "meaning": meaning, "sentence": sentence, "index": index}


def meanings_except(word: str) -> list:
    return [m for w, m, _ in WORDS if w != word]
