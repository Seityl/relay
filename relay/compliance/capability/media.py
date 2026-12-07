# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Outbound media limits per provider (#46)."""

from relay.compliance.capability.vocabulary import (
	MB,
	MEDIA,
	META,
	TWILIO,
	Decision,
	MediaSpec,
)

# --- media --------------------------------------------------------------

#: mime -> (kind, max bytes).
#: Twilio: "the maximum size limit is 20MB. The size limit for images is only
#: 5 MB." (/docs/whatsapp/guidance-whatsapp-media-messages) but
#: /docs/content/twilio-media says "16MB for WhatsApp" -- CONFLICTING, so the
#: LOWER (16 MB) is used for everything that is not an image. Supported types
#: per the same guidance page: JPG/PNG, PDF/DOC/DOCX/PPTX/XLSX, MP4,
#: OGG(opus)/AMR/AAC/MPEG, vCard.
_TWILIO_OTHER = 16 * MB
TWILIO_MEDIA = {
	"image/jpeg": ("image", 5 * MB),
	"image/png": ("image", 5 * MB),
	"application/pdf": ("document", _TWILIO_OTHER),
	"application/msword": ("document", _TWILIO_OTHER),
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document": ("document", _TWILIO_OTHER),
	"application/vnd.openxmlformats-officedocument.presentationml.presentation": (
		"document",
		_TWILIO_OTHER,
	),
	"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ("document", _TWILIO_OTHER),
	"video/mp4": ("video", _TWILIO_OTHER),
	"audio/ogg": ("audio", _TWILIO_OTHER),
	"audio/amr": ("audio", _TWILIO_OTHER),
	"audio/aac": ("audio", _TWILIO_OTHER),
	"audio/mpeg": ("audio", _TWILIO_OTHER),
	"text/vcard": ("contact", _TWILIO_OTHER),
	"text/x-vcard": ("contact", _TWILIO_OTHER),
}

#: Meta: images JPEG/PNG 5 MB; documents (PDF, Office, txt) 100 MB; audio and
#: video 16 MB (/whatsapp/business-phone-numbers/media). CONFIRMED. Static WebP
#: is allowed as an image there, but sticker-vs-image is not distinguishable
#: from a MIME type, so WebP is left out (conservative).
META_MEDIA = {
	"image/jpeg": ("image", 5 * MB),
	"image/png": ("image", 5 * MB),
	"application/pdf": ("document", 100 * MB),
	"application/msword": ("document", 100 * MB),
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document": ("document", 100 * MB),
	"application/vnd.ms-excel": ("document", 100 * MB),
	"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ("document", 100 * MB),
	"application/vnd.ms-powerpoint": ("document", 100 * MB),
	"application/vnd.openxmlformats-officedocument.presentationml.presentation": ("document", 100 * MB),
	"text/plain": ("document", 100 * MB),
	"audio/aac": ("audio", 16 * MB),
	"audio/amr": ("audio", 16 * MB),
	"audio/mpeg": ("audio", 16 * MB),
	"audio/mp4": ("audio", 16 * MB),
	"audio/ogg": ("audio", 16 * MB),
	"video/mp4": ("video", 16 * MB),
	"video/3gpp": ("video", 16 * MB),
}

MEDIA_RULES = {TWILIO: TWILIO_MEDIA, META: META_MEDIA}


def check_media(provider: str, media: MediaSpec | None) -> Decision:
	"""Validate one outbound media item against the provider's documented limits."""
	rules = MEDIA_RULES.get(provider)
	if rules is None:
		return Decision(True)
	if media is None or not media.mime_type:
		return Decision(False, "A media send must name its MIME type so its limits can be checked", "", MEDIA)
	mime = media.mime_type.split(";")[0].strip().lower()
	if mime not in rules:
		return Decision(False, f"{provider} WhatsApp does not accept {mime} as media", "", MEDIA)
	kind, limit = rules[mime]
	if media.size is not None and media.size > limit:
		return Decision(
			False,
			f"{mime} is {media.size / MB:.1f} MB; {provider} WhatsApp allows at most {limit // MB} MB",
			"",
			MEDIA,
		)
	if provider == TWILIO and kind == "document" and media.has_caption:
		# "Twilio does not support setting a filename or caption for documents
		# that are sent as media messages over WhatsApp."
		# (/docs/whatsapp/guidance-whatsapp-media-messages) -- refused rather
		# than sent without the words the caller thinks are attached.
		return Decision(False, "Twilio cannot attach a caption or filename to a WhatsApp document", "", MEDIA)
	return Decision(True)
