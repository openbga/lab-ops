# Accessibility of OpenBGA Lab Ops

Last checked 12 December 2026. This statement covers the staff application, client portal,
sign-in and account pages, and the Django administration pages shipped with Lab Ops.

## Using the application

- Use **Tab** and **Shift+Tab** to move between controls. **Escape** closes an open menu
  or calendar. Closing a form takes focus back to the control that opened it.
- Type a date in the format shown in the field. **Alt+Down arrow** opens its calendar.
  Screen readers can identify the calendar and whether it is open.
- The **Theme** button includes the current choice. Choose **Light**, **Dark** or **System**.
- For a failed submission, check the messages beside the fields. Moving back to a field
  with **Shift+Tab** or **Tab** reads its description again.
- If something prevents you using a page, contact the laboratory through its usual support
  channel. Include the page name, what you tried, your browser and any assistive technology
  you use. Leave out personal information, laboratory records and sign-in details.

## What we checked

The reference is [WCAG 2.1, levels A and AA](https://www.w3.org/TR/WCAG21/). The browser
suite uses the `wcag2a`, `wcag2aa`, `wcag21a` and `wcag21aa` rule groups in
[axe-core](https://github.com/dequelabs/axe-core/blob/develop/doc/API.md). These checks
cover detectable issues such as missing names and labels, contrast, page structure and
invalid control states. They cannot decide whether a page meets every success criterion.

| Check | Scope on the date above |
| --- | --- |
| Chromium 156 with axe-core 4.14.1 | Light and dark at 1366 × 860 and 390 × 844 CSS pixels. We used synthetic data for each of the 485 named pages in the Help inventory. |
| Application pages | 472 routes opened in a running test application, including 271 forms. Additional states included a ticket beside its queue, open Help, a calendar, an invalid date and an open account menu. |
| Conditional and error screens | 12 account screens, assistant consent and five error states rendered from the application templates with inert examples. These checks cover the visible page. They do not exercise real identity checks, enrolment, consent or delivery of links. |
| Keyboard and speech | Firefox ESR 153.9 with Orca 43.1 on Debian 12. We drove the keyboard and checked focus, accessibility information and the words Orca passed to its speech system. |

The keyboard and speech review covered sign-in, the dashboard, the staff ticket queue,
writing an internal note, opening and cancelling the file picker, the portal ticket list,
replying to a ticket, validation and cancellation on Add region, and changing theme.
It checked that a failed note kept its internal audience. The file button exposed the
action separately from the limits on size, count and type.

## Known gaps

- On six submissions of an empty portal reply, focus reached the message field every
  time. Orca read the error automatically five times. Leaving the field and returning
  to it read the error on the remaining attempt.
- Orca sometimes repeats a short file picker label and can announce an empty required
  field as invalid before the first submission.
- Automated checks still flag items for human review, including contrast over layered
  backgrounds, multiple field labels, inline links, table headers and some ARIA attributes.
  The tests report these separately from confirmed violations.
- We checked representative data and states. Different records, zoom levels, translations,
  browser extensions, mobile screen readers and combinations of assistive technologies
  may behave differently. The speech review captured utterances before synthesis. It
  did not include a listening study or direct testing by users with disabilities.
- Downloads, supplied documents, the presentation website, the browser's own dialogs
  and services outside Lab Ops are outside this check. No independent audit or
  certification has been carried out.

[Contributor instructions](../CONTRIBUTING.md#browser-journeys) explain how to repeat
the checks and add coverage for a new page.
