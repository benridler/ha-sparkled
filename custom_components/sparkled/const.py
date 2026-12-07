"""Constants for the Sparkled integration.

The pattern names are wire-order labels for the controller's cloud pattern
ids: the ids are what the controller puts on the wire; the names are its
operator-facing labels. Keep this list in sync with the controller's own
labels once they can be read over the wire.
"""

DOMAIN = "sparkled"

PATTERNS: tuple[tuple[int, str], ...] = (
    (0, "Nativity"),
    (1, "Sky Burst"),
    (2, "Ripple"),
    (3, "Sparkle"),
    (4, "Jesus Is Reason"),
    (5, "Spiral Swirl"),
    (6, "Happy Xmas"),
    (7, "Fireworks"),
    (8, "Starfield"),
    (9, "Dusk Wash"),
    (10, "String Chase"),
    (11, "Snowfall"),
    (12, "Meteor Shower"),
    (13, "Branch Bloom"),
    (14, "Sunset Wash"),
    (15, "Candy Cane"),
    (16, "Christmas Tree"),
    (17, "Santa Sleigh"),
    (18, "Gentle Twinkle"),
    (19, "Horizontal Sweep"),
    (20, "Vertical Sweep"),
    (21, "Comets"),
    (22, "Classic Multi"),
)

DEFAULT_NAME = "Sparkled"
DEFAULT_PORT = 81
DEFAULT_POLL = 5.0
