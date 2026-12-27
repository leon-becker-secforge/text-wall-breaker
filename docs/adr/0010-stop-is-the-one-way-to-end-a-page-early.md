# Stop is the one way to end a page early

`ask` had two buttons for leaving early: Cancel discarded the answers and said nothing, Stop
here sent them and demanded a reason. `review` had only Cancel, which kept the comments like
Stop. Now both pages have one button, Stop, and results name it `stopped` (before:
`cancelled`, and `interrupted` in `ask`).

Stop always sends what was entered. The reason is optional, because leaving without a word
was the one thing only Cancel could do, and closing the tab instead leaves the agent waiting
for 3 minutes. A stop without a reason does not say whether the answers still hold, so the
agent does not act on them and asks in the chat how to go on.

It takes two presses, also without a reason: the first opens the box, so a slip of the mouse
ends nothing and the operator is reminded that a reason helps.

This replaces the all-or-nothing cancel of `ask` in ADR 0002. That `review` keeps partial
comments stands, except that the agent acts on them only if the overall note says so.

Rejected:

- **Withholding the answers without a reason.** The same button would send or discard them
  depending on a text box.
- **Keeping the old names in the results.** One button would have two names there, neither
  the one on the page. Agents read the names from the tool description in each session.
