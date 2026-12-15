"""Preserve Telegram's result-vector order; auxiliary chats are not a rank list."""
def public_peer_rows(peer_ids, entities):
    rows = []
    seen = set()
    for peer_id in peer_ids:
        entity = entities.get(peer_id)
        if not entity or not entity.get("username") or peer_id in seen:
            continue
        if not (entity.get("broadcast") or entity.get("megagroup")):
            continue
        seen.add(peer_id)
        rows.append({"username": entity["username"], "title": entity.get("title", "")[:200]})
        if len(rows) == 10:
            break
    return rows