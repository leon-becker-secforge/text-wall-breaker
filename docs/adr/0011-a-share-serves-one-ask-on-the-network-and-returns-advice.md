# A share serves one ask on the network and returns advice

An operator who cannot answer a question can share the `ask` with one guest on the local
network. Until now every listener was bound to loopback, so this is the first page another
machine can open.

The guest sends advice, never an answer. The agent acts on an answer with the operator's
permissions, and free text is an instruction to it, so nothing from the network reaches the
agent before the operator has read it. The operator takes the advice over and sends the
answer. A chat message from the guest in a live session waits until the operator passes it
on. The result does not say that a guest helped: what the operator sends is their own
answer, as in [ADR 0005](./0005-a-live-session-owns-its-tab-and-ask-has-them-too.md).

Only the operator starts a share, on the page. An agent has no argument for it, because it
could otherwise expose a project on the network unseen.

A share is served over plain HTTP, and the dialog says so. Someone who can intercept the
network's traffic can read the ask and alter the advice. The share has a listener and a
secret of its own, apart from the operator's page. It listens on one address, only while the
share is open, on a port from a small fixed range, so that one firewall rule is enough.

Rejected:

- **HTTPS with a self-signed certificate.** It needs a new dependency and greets each guest
  with a browser warning. Nobody compares the fingerprint, so it stops only passive
  listening.
- **The guest's answer going straight to the agent.** Anyone with the link could instruct it.
- **A file to send, with an answer to paste back.** It opens no port and works anywhere, but
  takes two manual steps and is not live.
- **A random port.** A firewall that blocks incoming connections cannot allow it in advance.
