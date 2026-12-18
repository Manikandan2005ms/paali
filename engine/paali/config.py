"""Farm numbers.

EVERY VALUE HERE IS AN ASSUMPTION for the demo. Confirm thresholds, watering
effect and crop values with a Krishi Vigyan Kendra before anyone relies on them.
"""

# Leaf temperature (C) at or below which the crop is damaged.
DAMAGE_C = {"potato": -0.5, "mustard": -1.5, "cumin": -0.5, "gram": -0.5, "vegetables": 0.0}

# Rupees at risk per acre if the crop freezes.
VALUE_PER_ACRE = {"potato": 45000, "mustard": 18000, "cumin": 35000, "gram": 15000, "vegetables": 40000}

# How much the growth stage matters.
STAGE_FACTOR = {"flowering": 1.0, "pod": 0.9, "tuber": 0.8, "vegetative": 0.5}

WATER_LIFT_C = 1.5          # watering raises leaf temperature by about 0.5 to 2 C
SAFE_MARGIN_C = 0.5         # this far above the damage point counts as safe
PROTECTED_DAYS = 3          # watered this recently: no turn needed tonight
FAIRNESS_STEP = 0.05        # value boost per earlier night a farmer lost out
FAIRNESS_CAP = 4

# Night-wide forecast correction from thermometer readings.
CORRECTION_MIN_C, CORRECTION_MAX_C = -3.0, 10.0
CORRECTION_SHRINK = 0.25    # weight of "the forecast is right" against readings

# Cold offset learning (blueprint 5D).
OFFSET_MIN_C, OFFSET_MAX_C, OFFSET_STEP_C = -2.0, 10.0, 0.25
OFFSET_PRIOR_MEAN_C, OFFSET_PRIOR_SD_C = 1.5, 1.2
LEAF_SLACK_C = 1.5          # leaf temperature error when reading a yes/no answer
READING_SD_C = 0.5          # thermometer error
FROST_FORMS_AT_C = 0.0

REPLY_TIMEOUT_SECONDS = 300
CALL_LEAD_MINUTES = 10
MIN_GAIN_RUPEES = 500       # ask a question only if it is worth at least this
