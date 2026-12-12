from django import template

from approvals.setup_summary import plan

register = template.Library()


@register.simple_tag
def approval_plan(user, form):
    return plan(user, form)
