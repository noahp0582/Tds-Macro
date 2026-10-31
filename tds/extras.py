"""Optional main-lobby helpers: auto equip, party, playtime rewards.

These depend on TDS menus that change often. Each one logs and returns False when a
template is missing, so the run continues without it.

Templates:
  inventory.png, inventory_search.png, equip.png, close.png    tower inventory
  party.png, party_name_box.png, party_invite.png              party host
  accept_invite.png                                            party member
  rewards.png, claim.png, close_rewards.png                    playtime rewards
"""


def _need(ctx, name, timeout=3):
    match = ctx.wait_for(name, timeout)
    if not match:
        ctx.log(f"Missing or not visible: templates/{name}")
    return match


def equip_towers(ctx, towers):
    """Equip the strat's required towers. Verify your hotbar the first time."""
    if not towers:
        return True
    ctx.log(f"Equipping towers: {', '.join(towers)}")
    button = _need(ctx, "inventory.png")
    if not button:
        return False
    ctx.click_match(button)
    for tower in towers:
        search = _need(ctx, "inventory_search.png")
        if not search:
            return False
        ctx.click_match(search)
        ctx.write(tower)
        ctx.sleep(500)
        ctx.click(search.x, search.y + round(ctx.client()[3] * 0.12))  # first result card
        equip = _need(ctx, "equip.png", 2)
        if equip:
            ctx.click_match(equip)
        else:
            ctx.log(f"Could not equip {tower} (already equipped or not owned)")
    close = ctx.find("close.png")
    if close:
        ctx.click_match(close)
    return True


def host_party(ctx, members):
    names = [m.strip() for m in members.split(",") if m.strip()]
    if not names:
        return True
    ctx.log(f"Inviting {', '.join(names)}")
    button = _need(ctx, "party.png")
    if not button:
        return False
    ctx.click_match(button)
    for name in names:
        box = _need(ctx, "party_name_box.png")
        if not box:
            return False
        ctx.click_match(box)
        ctx.write(name)
        invite = _need(ctx, "party_invite.png")
        if invite:
            ctx.click_match(invite)
        ctx.sleep(500)
    close = ctx.find("close.png")
    if close:
        ctx.click_match(close)
    return True


def accept_party(ctx, timeout_s=120):
    ctx.log("Waiting for a party invite")
    accept = ctx.wait_for("accept_invite.png", timeout_s)
    if not accept:
        ctx.log("No party invite arrived")
        return False
    ctx.click_match(accept)
    return True


def claim_rewards(ctx):
    button = ctx.find("rewards.png")
    if not button:
        return False
    ctx.log("Claiming playtime rewards")
    ctx.click_match(button)
    ctx.sleep(800)
    if not ctx.dry_run:
        from . import vision

        for claim in vision.find_all("claim.png", ctx.client()):
            ctx.click_match(claim)
            ctx.sleep(400)
    close = ctx.find("close_rewards.png") or ctx.find("close.png")
    if close:
        ctx.click_match(close)
    return True
