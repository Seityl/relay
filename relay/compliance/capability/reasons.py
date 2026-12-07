# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""User-facing reasons for every non-allowed state (#46).

Kept on the server so RxFlow renders them verbatim (Rulebook Rule).
"""

#: User-facing copy for every non-allowed state, kept on the server so RxFlow
#: renders it verbatim (Rulebook Rule). Starting point: twilio-profile-types.md
#: §(b) "States the system must model".
REASONS = {
	"profile.none": "Messaging is not yet active: this account has no Twilio identity profile. "
	"An administrator must create one in Twilio Trust Hub. Messages will not be sent.",
	"profile.reviewing": "Messaging is not yet active: Twilio is reviewing this account's identity "
	"(usually within 48 hours). Messages will not be sent.",
	"profile.draft": "Messaging is not yet active: this account's Twilio identity profile is still a "
	"draft. An administrator must submit it in Twilio Trust Hub. Messages will not be sent.",
	"profile.rejected": "Twilio rejected this account's identity profile. An administrator must fix and "
	"resubmit it in Twilio Trust Hub. Messages will not be sent.",
	"profile.approved.individual": "This messaging account is registered to an individual. WhatsApp is "
	"available. SMS is limited to international one-way messages, with no sender name and no US "
	"delivery. Toll-free, short codes, sender names and onboarding other pharmacies need a business "
	"profile.",
	"profile.converting": "Upgrade to business profile in review. Current features keep working; "
	"business-only features unlock after approval.",
	"credentials": "Twilio refused the account's credentials (20003) although its identity profile is "
	"approved: check the Auth Token, the Account SID, the region and the subaccount.",
	"wa.sender.not_online": "The WhatsApp number is not online ({status}), so nothing can be sent from it.",
	"wa.sender.missing": "Twilio has no WhatsApp sender {sender} on this account, so nothing can be sent from it.",
	"wa.meta.unverified": "WhatsApp daily limit: {limit} new patient conversations per 24 hours until the "
	"pharmacy completes Meta business verification.",
	"wa.displayname.rejected": "WhatsApp display name was rejected by Meta. Sending is limited to 250 per "
	"day and the number may be disconnected.",
	"wa.outside_24h_window": "Patient hasn't messaged in 24 hours: only approved templates (e.g. "
	"ready-for-pickup) can be sent.",
	"wa.limit.reached": "The WhatsApp daily limit of {limit} new patient conversations is used up for the "
	"last 24 hours. Replies to patients who wrote in the last 24 hours still go.",
	"consent.optout": "Patient opted out of messages.",
	"consent.marketing_stop": "Patient stopped marketing messages.",
	"consent.marketing_hold": "WhatsApp limits marketing to this patient; try again after {until}.",
	"consent.opt_in_missing": "No opt-in is recorded for this patient, and this account requires one "
	"before starting a conversation.",
	"template.paused": "The template {name} is paused by WhatsApp for low quality.",
	"template.disabled": "The template {name} is disabled by WhatsApp.",
	"template.not_approved": "The template {name} is not approved ({status}).",
	"service_tier.exhausted": "This number used its {limit} free WhatsApp replies this month and no "
	"payment method is on file with Meta, so replies would not be delivered.",
	"quality.throttled": "WhatsApp is rate-limiting this number for spam or low quality; try again later.",
	"sms.unavailable.us": "SMS to US numbers is not available on this account.",
	"sms.dm.oneway": "Patients can't reply by SMS in Dominica; use WhatsApp for replies and photos.",
	"sms.no_alpha": "Sender names require a business profile.",
	"sms.dest.landline": "This number is a landline and can't receive SMS.",
	"sms.optout": "Patient opted out of SMS (replied STOP).",
	"content.rejected.rx_promo": "Promotional messages about prescription drugs are not allowed; only "
	"transactional ones (pickup, refill reminder, receipt) may be sent.",
	"sms.not_offered": "Relay has no SMS channel; SMS is not offered.",
}
