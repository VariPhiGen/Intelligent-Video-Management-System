"""rules — automation rules: what a rule matches, and acting on it.

  rules         what a rule matches; pure functions, no I/O, no ambient clock
  rules_engine  the impure half of the rule engine
  rule_store    the rule queries routers/rules.py needs
  alert_store   the alert queries routers/alerts.py needs

Import the modules themselves (`from backend.services.rules import rules`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.
"""
