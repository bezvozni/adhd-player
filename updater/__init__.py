"""The update module (#330): one owner of every update of the player, its page, its worker and its exe.

`rules.py` holds the rules as pure functions. Nothing imports this package yet: `updates.py` decides until the switch
(step 19 of the plan in #330), when `updater/owner.py` takes over and `updates.py` stays at its path as the facade.
"""
