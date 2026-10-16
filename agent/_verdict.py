"""Evidence-based scenario outcomes.

Exit 0: the required observations demonstrate the scenario.
Exit 1: usable observations contradict the expected behavior.
Exit 2: transport, inference, or evidence is insufficient.
A contradiction takes precedence when combining scenarios.
"""

EXIT_DEMONSTRATED = 0
EXIT_CONTRADICTED = 1
EXIT_INCONCLUSIVE = 2


class RunVerdict:
    """Accumulates what a run actually observed."""

    def __init__(self):
        self.demonstrated = 0
        self.contradicted = False
        self.inconclusive = 0
        self.notes = []

    def demonstrate(self, note=None):
        self.demonstrated += 1
        if note:
            self.notes.append(("demonstrated", note))

    def contradict(self, note=None):
        self.contradicted = True
        if note:
            self.notes.append(("contradicted", note))

    def inconclude(self, note=None):
        self.inconclusive += 1
        if note:
            self.notes.append(("inconclusive", note))

    @property
    def exit_code(self):
        if self.contradicted:
            return EXIT_CONTRADICTED
        if self.inconclusive or not self.demonstrated:
            return EXIT_INCONCLUSIVE
        return EXIT_DEMONSTRATED

    @property
    def label(self):
        return {
            EXIT_DEMONSTRATED: "DEMONSTRATED",
            EXIT_CONTRADICTED: "CONTRADICTED",
            EXIT_INCONCLUSIVE: "INCONCLUSIVE",
        }[self.exit_code]
