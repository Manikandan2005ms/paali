"""Message text. Code fills in every time and number; no model writes them."""


def _button(label, action, turn_id=None, **extra):
    button = {"label": label, "action": action, **extra}
    if turn_id:
        button["turnId"] = turn_id
    return button


def call(farmer, turn, who):
    name = farmer.get("name", "")
    if who == "buddy":
        text = f"{name} ji, paas wale khet ki baari {turn['start']} baje hai aur jawab nahin aaya. Kya aap dekhenge?"
    else:
        text = f"{name} ji, aapki paani ki baari {turn['start']} baje hai, {turn['minutes']} minute. Aayenge?"
    return text, [_button("Haan", "accept", turn["turnId"]), _button("Nahin", "decline", turn["turnId"])]


def captain_plan(plan, changed=False):
    head = plan["headline"]
    opening = "Plan badal gaya" if changed else "Aaj raat paale ka khatra"
    return (
        f"{opening}: {head['onShift']} kisaan ki baari, {head['canSleep']} so sakte hain. "
        "Plan dekh kar manzoori dein.",
        [_button("Plan dekhein", "open_plan")],
    )


def frost_question(farmer, field_id):
    text = f"{farmer.get('name', '')} ji, aaj subah patton par paala tha?"
    return text, [
        _button("Haan", "frost_yes", fieldId=field_id),
        _button("Nahin", "frost_no", fieldId=field_id),
    ]


def receipt(plan, watered, unanswered):
    head = plan["headline"]
    text = (
        f"Raat ka hisaab: {watered} khet ko paani mila, {unanswered} baari par jawab nahin aaya, "
        f"{head['noTime']} khet ko pump ka samay nahin mila, "
        f"{head['beyondSaving']} khet paani se nahin bach sakte the."
    )
    return text, []
