from django import template

register = template.Library()


@register.filter
def single_line(value: str) -> str:
    return " ".join(value.splitlines())
