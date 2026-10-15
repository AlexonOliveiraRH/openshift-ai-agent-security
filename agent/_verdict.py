"""Three-state outcome for a demo run.

A scenario can end three ways, and conflating them is how a demo comes to
assert things that did not happen:

  demonstrated   the thing the scenario claims actually occurred and was
                 observed - the secrets read was attempted and refused
  contradicted   the opposite occurred - the secrets read succeeded
  inconclusive   nothing was learned - the model named no tool, inference
                 failed, the endpoint was unreachable

Before this existed, the scope-violation scenario printed "RHBK's scope
enforcement blocked it" at the end of every run, including runs where the
agent never called the secrets endpoint. An inconclusive run looked
identical to a successful one, on stage and in CI.

Exit codes let a script tell them apart.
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
