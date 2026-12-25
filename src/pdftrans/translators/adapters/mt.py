"""Official translation protocols. Bing uses a configured Microsoft bearer token."""

import hashlib
import hmac
import time
from datetime import UTC, datetime

import httpx

from pdftrans.config.languages import language_for
from pdftrans.config.models import ProviderProfile

from ..base import Adapter, ProviderData, response_object, single_translation, usage_count
from ..types import Payload, TranslateRequest, TranslateResponse, TranslationError, Usage
from .markup import inline_text


class AzureMTAdapter(Adapter):
    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        params = {
            "api-version": "3.0",
            "from": language_for(profile.provider, request.lang_in),
            "to": language_for(profile.provider, request.lang_out),
        }
        headers: dict[str, str] = {}
        if profile.options.region:
            headers["Ocp-Apim-Subscription-Region"] = profile.options.region
        text, marked = inline_text(request.text)
        if marked:
            params["textType"] = "html"
        return Payload(
            profile.base_url + "/translate",
            [{"Text": text}],
            params,
            headers,
            response_format="inline" if marked else "text",
        )

    def authenticate(self, request: httpx.Request, key: str) -> None:
        request.headers["Ocp-Apim-Subscription-Key"] = key

    def parse(self, data: ProviderData) -> TranslateResponse:
        rows = single_translation(data)["translations"]
        return TranslateResponse(single_translation(rows)["text"])


class BingAdapter(AzureMTAdapter):
    authenticate = Adapter.authenticate


class GoogleAdapter(Adapter):
    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        text, marked = inline_text(request.text)
        return Payload(
            profile.base_url,
            {
                "q": text,
                "source": request.lang_in,
                "target": request.lang_out,
                "format": "html" if marked else "text",
            },
            response_format="inline" if marked else "escaped",
        )

    def authenticate(self, request: httpx.Request, key: str) -> None:
        request.headers["X-Goog-Api-Key"] = key

    def parse(self, data: ProviderData) -> TranslateResponse:
        return TranslateResponse(
            single_translation(response_object(data)["data"]["translations"])["translatedText"]
        )


class TencentMTAdapter(Adapter):
    def prepare(self, profile: ProviderProfile, request: TranslateRequest) -> Payload:
        return Payload(
            profile.base_url + "/",
            {
                "SourceText": request.text,
                "Source": language_for("tencent_mt", request.lang_in),
                "Target": language_for("tencent_mt", request.lang_out),
                "ProjectId": 0,
            },
            headers={
                "X-TC-Action": "TextTranslate",
                "X-TC-Version": "2018-03-21",
                "X-TC-Region": profile.options.region or "ap-guangzhou",
                "Content-Type": "application/json; charset=utf-8",
            },
        )

    def authenticate(self, request: httpx.Request, key: str) -> None:
        secret_id, sep, secret = key.partition(":")
        if not sep or not secret or not secret_id:
            raise TranslationError("invalid_credentials", fatal=True)
        timestamp = int(time.time())
        date = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
        scope = f"{date}/tmt/tc3_request"
        canonical = (
            f"POST\n{request.url.path}\n\ncontent-type:{request.headers['Content-Type']}\n"
            f"host:{request.headers['Host']}\n\ncontent-type;host\n"
            + hashlib.sha256(request.content).hexdigest()
        )
        to_sign = (
            f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n"
            + hashlib.sha256(canonical.encode()).hexdigest()
        )
        signing_key = ("TC3" + secret).encode()
        for part in (date, "tmt", "tc3_request"):
            signing_key = hmac.digest(signing_key, part.encode(), "sha256")
        signature = hmac.digest(signing_key, to_sign.encode(), "sha256").hex()
        request.headers["X-TC-Timestamp"] = str(timestamp)
        request.headers["Authorization"] = (
            f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, SignedHeaders=content-type;host, "
            f"Signature={signature}"
        )

    def usage(self, data: ProviderData) -> Usage:
        if not isinstance(data, dict):
            return Usage()
        try:
            return Usage(characters=usage_count(data["Response"].get("UsedAmount")))
        except (KeyError, TypeError, AttributeError):
            return Usage()

    def parse(self, data: ProviderData) -> TranslateResponse:
        result = response_object(data)["Response"]
        if "Error" in result:
            code = result["Error"]["Code"].split(".")[0]
            if code in {"AuthFailure", "UnauthorizedOperation"}:
                raise TranslationError("401", fatal=True)
            if code in {"RequestLimitExceeded", "LimitExceeded"}:
                raise TranslationError("429", retryable=True)
            raise TranslationError("provider_error", retryable=code == "InternalError")
        return TranslateResponse(result["TargetText"])
