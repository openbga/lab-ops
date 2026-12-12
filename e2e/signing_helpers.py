"""Use the signing form visible to the current Playwright account."""


def fill_signature(page, username, password):
    page.locator('[name="confirm_username"]:visible').fill(username)
    page.locator('[name="confirm_password"]:visible').fill(password)
