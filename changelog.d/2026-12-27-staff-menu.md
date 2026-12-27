---
date: 2026-12-27
type: changed
impact: high
title: Choose your favorite pages
area: Navigation
highlight: true
pr: 284
---
Open Menu to search by task. Select the star beside a page to add it to the top bar and Quick access. Select it again to remove it.

Administrators can choose starting favorites for each staff role under Setup, Menu defaults. Choose Use role defaults in Quick access to follow those choices again.

## Technical notes

Apply migration `core.0024_menu_defaults` before starting the new application code. It adds the laboratory’s menu choices and their revision. People who already saved a list of pinned pages keep it as their favorites.
