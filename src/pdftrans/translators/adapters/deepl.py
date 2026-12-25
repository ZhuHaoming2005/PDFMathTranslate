import httpx

from pdftrans.config.languages import language_for
from pdftrans.config.models import ProviderProfile

from ..base import Adapter, ProviderData, response_object, single_translation, usage_count
from ..types import Payload, TranslateRequest, TranslateResponse, Usage
from .markup import inline_text


class DeepLAdapter(Adapter):
    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        text, marked = inline_text(request.text, xml=True)
        body: dict[str, object] = {
            "text": [text],
            "source_lang": language_for("deepl", request.lang_in, source=True),
            "target_lang": language_for("deepl", request.lang_out),
            "show_billed_characters": True,
        }
        if profile.model_id:
            body["model_type"] = profile.model_id
        if marked:
            body.update(tag_handling="xml", ignore_tags=["ph"], non_splitting_tags=["span", "ph"])
        return Payload(
            profile.base_url + "/translate", body, response_format="inline" if marked else "text"
        )

    def authenticate(self, request: httpx.Request, key: str) -> None:
        request.headers["Authorization"] = "DeepL-Auth-Key " + key

    def usage(self, data: ProviderData) -> Usage:
        if not isinstance(data, dict):
            return Usage()
        try:
            return Usage(characters=usage_count(data["translations"][0].get("billed_characters")))
        except (KeyError, IndexError, TypeError, AttributeError):
            return Usage()

    def parse(self, data: ProviderData) -> TranslateResponse:
        return TranslateResponse(single_translation(response_object(data)["translations"])["text"])
