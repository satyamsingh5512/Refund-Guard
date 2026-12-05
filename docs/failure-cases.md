# Where the agent still gets it wrong

This file must be filled from real eval runs: pick 5 to 10 held-out tickets from the "Tickets the agent got wrong" table in `docs/eval-report.md`, open each trace, and write down what happened.

No real-model eval has been run yet, so there is nothing honest to put here. Use this template per case:

## <ticket id>: <scenario>

- Ticket: (quote the ticket text)
- Label: action, payment, amount
- Agent: action, payment, amount, confidence
- Policy result and rules that fired
- Trace: link
- What went wrong: (which node: classify, gather, policy search, draft)
- Why, my best guess:
- Would a prompt change fix it without breaking other tickets? (check on the dev split only)

## Known weak spots to look at first

These come from how the system is built, not from measured results:

- Payment age depends on the model reading `age_days`; prompt v1 does not mention that field, v2 does.
- Hinglish partial-refund tickets name the item in Hindi word order; small local models may miss which item.
- The default hash embedder ranks policy sections by shared words, so an unusual wording can pull the wrong section.
- Templated ticket text: the 175 tickets come from a generator, so they are less varied than real tickets.
