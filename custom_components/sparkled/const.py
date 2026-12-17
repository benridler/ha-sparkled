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

# The box takes brightness as b = 5..180 (fuse-clamped on the box itself);
# HA's light brightness is 0..255. The two map linearly across that range.
BOX_B_MIN = 5
BOX_B_MAX = 180

# Per-pattern table ranges (the box's own clamp ranges for speed percent and dwell seconds)
SPEED_MIN = 0
SPEED_MAX = 400
DWELL_MIN = 1
DWELL_MAX = 600
MINUTES_PER_DAY = 1440

# The box's speed percent has 50 as its own default and what the page calls the
# 4x pace. HA presents speed as a percent OF THAT NORMAL: 100 % = box 50 (4.0x),
# in coarse 50 % steps; each step is 25 box percent, 2x of pace (50 % = 2.0x).
SPEED_NORMAL = 50
SPEED_STEP = 50
SPEED_HA_MIN = 0
SPEED_HA_MAX = SPEED_MAX * 100 // SPEED_NORMAL  # 800 %


def ha_to_box_speed(ha_pct: int) -> int:
    """Map HA's percent-of-normal onto the box's raw speed percent (0..400)."""
    ha_pct = max(SPEED_HA_MIN, min(SPEED_HA_MAX, int(ha_pct)))
    return round(ha_pct * SPEED_NORMAL / 100)


def box_to_ha_speed(box_pct: int) -> int:
    """Inverse of ha_to_box_speed: the box's raw percent as percent of normal."""
    box_pct = max(SPEED_MIN, min(SPEED_MAX, int(box_pct)))
    return round(box_pct * 100 / SPEED_NORMAL)


def ha_to_box_brightness(ha: int) -> int:
    """Map Home Assistant's 1..255 brightness onto the box's 5..180 range."""
    ha = max(1, min(255, int(ha)))
    return BOX_B_MIN + round((ha - 1) * (BOX_B_MAX - BOX_B_MIN) / 254)


def box_to_ha_brightness(box_b: int) -> int:
    """Inverse of ha_to_box_brightness, clamped to the box's fuse-safe range."""
    box_b = max(BOX_B_MIN, min(BOX_B_MAX, int(box_b)))
    return 1 + round((box_b - BOX_B_MIN) * 254 / (BOX_B_MAX - BOX_B_MIN))
