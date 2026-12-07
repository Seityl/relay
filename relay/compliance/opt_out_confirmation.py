# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The STOP confirmation's one-message consent exemption -- pure (#54).

WHY this exists. Relay records an inbound STOP as an opt-out after the rules
have run, so the Stop rule's confirmation ("You have been unsubscribed ...")
is queued while the contact can still be messaged. By the time the queue
dispatches it, the contact is opted out, and the send-time consent check
cancelled it. Proven on rxflow-dev (#54): the row ended `Cancelled`,
"Contact has opted out of messaging", so the patient never learned their
STOP had worked. Telling them is the expected behaviour of an opt-out
(Twilio and carriers send exactly one confirmation), and it is the only
message an opted-out contact may receive.

WHAT it allows: exactly one outbound row, the reply to the STOP itself. All
of these must hold, and each is a fact the queue reads from the database:

- the row references a Relay Message (the rule engine's auto-reply sets this
  to the inbound it answers);
- that message is Incoming, from the row's own contact;
- its text is a whole-message opt-out (the same predicate that recorded it);
- the contact's consent in force is the Opt-Out recorded FROM that message,
  so a reply to an older STOP, or one after a later START/STOP, is refused;
- it is the only outbound row referencing that message.

Why that is narrow enough to stand in for "created by the Stop rule": no
other writer can produce such a row. `send_message` refuses an opted-out
contact before it queues anything, and the opt-out from a STOP is recorded
only after the rules for that STOP have run -- so the only rows that can
reference the STOP and be queued are the rules' replies in that same
request. If more than one exists, none is exempt.

Anything else to an opted-out contact is refused exactly as before.
"""

from relay.intent.keywords import OPT_OUT, consent_event_for


def is_opt_out_confirmation(
	*,
	reference_doctype: str,
	reference_name: str,
	row_contact: str,
	inbound_direction: str,
	inbound_contact: str,
	inbound_text: str,
	opted_out_by: str,
	replies_to_inbound: int,
) -> bool:
	"""True only for the single reply to the STOP that opted the contact out.

	Args:
		reference_doctype, reference_name: the outbound row's reference.
		row_contact: the outbound row's contact.
		inbound_direction, inbound_contact, inbound_text: the referenced message.
		opted_out_by: the source message of the consent event in force when
			it is an Opt-Out, else "".
		replies_to_inbound: outbound rows referencing the referenced message.
	"""
	return (
		reference_doctype == "Relay Message"
		and bool(reference_name)
		and inbound_direction == "Incoming"
		and bool(row_contact)
		and inbound_contact == row_contact
		and consent_event_for(inbound_text) == OPT_OUT
		and opted_out_by == reference_name
		and replies_to_inbound == 1
	)
