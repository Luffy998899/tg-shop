def format_warranty(days: int) -> str:
    if days <= 0:
        return "No warranty"
    years = round(days / 365)
    if years and abs(days - years * 365) <= 15:
        return f"{years} year" + ("s" if years != 1 else "")
    months = round(days / 30)
    if months and abs(days - months * 30) <= 2:
        return f"{months} month" + ("s" if months != 1 else "")
    return f"{days} day" + ("s" if days != 1 else "")
