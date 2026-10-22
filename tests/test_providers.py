import base64
from types import SimpleNamespace

import pytest
from aiohttp import web
from plugin.domain import (
    APIErrorType,
    ApiRequest,
    ApiType,
    ConnectionPreset,
    GenerationConfig,
    PluginError,
)
from plugin.providers.google import GoogleProvider
from plugin.providers.manager import ProviderManager
from plugin.providers.openai import OpenAIImagesProvider, OpenAIProvider


def make_request(**changes):
    preset = ConnectionPreset(
        name="images",
        api_type=ApiType.OPENAI_IMAGES,
        api_base="https://example.test/v1",
        model="gpt-image-2.5",
        api_keys=["test-key"],
    )
    request = ApiRequest(
        api_key="test-key", preset=preset, gen_config=GenerationConfig(prompt="a circle")
    )
    for name, value in changes.items():
        setattr(request, name, value)
    return request


@pytest.mark.parametrize(
    "base,kind,expected",
    [
        (
            "https://example.test",
            "images_generations",
            "https://example.test/v1/images/generations",
        ),
        ("https://example.test/v1/images", "images_edits", "https://example.test/v1/images/edits"),
        ("https://example.test/v1/images/generations", "models", "https://example.test/v1/models"),
        (
            "https://example.test/api/v3",
            "images_generations",
            "https://example.test/api/v3/images/generations",
        ),
        (
            "https://example.test/api/v3/images/edits?route=test",
            "models",
            "https://example.test/api/v3/models?route=test",
        ),
    ],
)
def test_endpoint_resolution(base, kind, expected):
    assert OpenAIProvider._resolve_endpoint(base, kind) == expected


def test_images_defaults_omit_unsupported_gateway_fields():
    request = make_request()
    payload = OpenAIImagesProvider(None)._build_images_generations_payload(request)
    assert payload == {"model": "gpt-image-2.5", "prompt": "a circle", "n": 1}


def test_extra_body_nested_merge_variables_and_null_omission():
    request = make_request()
    request.preset.extra_config = {
        "extra_body": {
            "size": "2048x2048",
            "parameters": {"steps": "{{steps}}", "seed": 3},
            "negative_prompt": "{{negative_prompt}}",
            "n": 2,
        }
    }
    request.gen_config.extra_params = {"parameters": {"seed": 8}, "n": None}
    payload = OpenAIImagesProvider(None)._build_images_generations_payload(request)
    assert payload["parameters"] == {"steps": 20, "seed": 8}
    assert payload["size"] == "2048x2048"
    assert "n" not in payload
    assert "negative_prompt" not in payload
    assert request.preset.extra_config["extra_body"]["parameters"]["seed"] == 3


@pytest.mark.parametrize("field", ["model", "prompt", "image", "api_key", "messages", "stream"])
def test_dynamic_parameters_cannot_replace_input_or_identity(field):
    request = make_request()
    request.gen_config.extra_params = {field: "override"}
    with pytest.raises(ValueError):
        OpenAIImagesProvider(None)._build_images_generations_payload(request)


def test_authentication_headers_are_protected():
    request = make_request()
    request.preset.extra_config = {"extra_headers": {"Authorization": "override"}}
    with pytest.raises(ValueError):
        OpenAIImagesProvider(None)._headers(request)


def test_images_size_and_ratio_are_preserved():
    provider = OpenAIImagesProvider(None)
    assert provider._map_images_api_size("1024x1536") == "1024x1536"
    assert provider._map_images_api_size("auto") == "auto"
    assert provider._map_images_api_size("1K", "gpt-image-1", "9:16") == "1024x1536"
    request = make_request()
    request.preset.model = "grok-imagine-image-2.0"
    request.gen_config.aspect_ratio = "16:9"
    request.gen_config.image_size = "2K"
    payload = provider._build_images_generations_payload(request)
    assert payload["aspect_ratio"] == "16:9"
    assert payload["resolution"] == "2k"
    assert "size" not in payload


def test_response_extracts_all_images_and_content_parts():
    provider = OpenAIImagesProvider(None)
    assert provider._extract_images(
        {"data": [{"url": "https://example.test/one.png"}, {"b64_json": "aGk="}]}
    ) == ["https://example.test/one.png", "data:image/png;base64,aGk="]
    assert provider._extract_images(
        {
            "choices": [
                {
                    "message": {
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {"url": "https://example.test/two.png"},
                            }
                        ]
                    }
                }
            ]
        }
    ) == ["https://example.test/two.png"]


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (400, '{"error":{"message":"invalid size"}}', APIErrorType.INVALID_ARGUMENT),
        (401, '{"error":{"message":"invalid api key"}}', APIErrorType.AUTH_FAILED),
        (
            503,
            '{"error":{"code":"model_not_found","message":"No available channel"}}',
            APIErrorType.NOT_FOUND,
        ),
        (429, '{"error":{"message":"Rate limit"}}', APIErrorType.RATE_LIMIT),
    ],
)
def test_http_errors_keep_actionable_classification(status, body, expected):
    assert OpenAIProvider(None)._http_error(status, body).error_type is expected


async def test_transport_sends_all_edit_images_and_extra_params():
    received = []

    async def edits(request):
        reader = await request.multipart()
        while part := await reader.next():
            received.append((part.name, await part.read(), part.filename))
        return web.json_response(
            {
                "data": [
                    {"b64_json": base64.b64encode(b"image-one").decode()},
                    {"b64_json": base64.b64encode(b"image-two").decode()},
                ]
            }
        )

    app = web.Application()
    app.router.add_post("/v1/images/edits", edits)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    request = make_request(image_bytes_list=[b"\x89PNG\r\n\x1a\none", b"\x89PNG\r\n\x1a\ntwo"])
    request.preset.api_base = f"http://127.0.0.1:{port}"
    request.gen_config.extra_params = {"quality": "low", "seed": 7}
    import aiohttp

    try:
        async with aiohttp.ClientSession() as session:
            result = await OpenAIImagesProvider(session).generate(request)
        assert result.is_ok()
        assert result.value.images == [b"image-one", b"image-two"]
        assert [name for name, _, filename in received if filename] == ["image[]", "image[]"]
        assert ("quality", b"low", None) in received
        assert ("seed", b"7", None) in received
    finally:
        await runner.cleanup()


async def test_bad_argument_never_retries_or_cools_key():
    manager = ProviderManager()
    provider = SimpleNamespace(generate=None)
    calls = []

    async def generate(request):
        calls.append(request.api_key)
        from plugin.utils import Err

        return Err(PluginError(APIErrorType.INVALID_ARGUMENT, "bad size"))

    provider.generate = generate

    async def get_provider(_):
        return provider

    manager._get_provider_instance = get_provider
    request = make_request()
    request.preset.api_keys = ["one", "two"]
    result = await manager.generate(request)
    assert result.is_err()
    assert len(calls) == 1
    assert manager._cooldown_keys == {}


async def test_same_key_cooldown_is_scoped_to_connection():
    manager = ProviderManager()
    first = make_request().preset
    second = make_request().preset
    second.api_base = "https://other.example.test/v1"
    manager._mark_key_cooldown("test-key", APIErrorType.AUTH_FAILED, first)
    with pytest.raises(PluginError):
        await manager._get_valid_key(first)
    assert await manager._get_valid_key(second) == "test-key"
    assert manager.get_cached_key_status("test-key", first)
    assert not manager.get_cached_key_status("test-key", second)


async def test_google_parameters_merge_without_losing_default_modalities():
    request = make_request()
    request.preset.extra_config = {"extra_body": {"generationConfig": {"temperature": 0.2}}}
    payload = await GoogleProvider(None)._build_payload(request, "gemini-image")
    assert payload["generationConfig"]["temperature"] == 0.2
    assert payload["generationConfig"]["responseModalities"] == ["TEXT", "IMAGE"]


async def test_nested_null_can_remove_generated_google_default():
    request = make_request()
    request.gen_config.aspect_ratio = "16:9"
    request.preset.extra_config = {"extra_body": {"generationConfig": {"temperature": 0.2}}}
    request.gen_config.extra_params = {"generationConfig": {"imageConfig": None}}
    payload = await GoogleProvider(None)._build_payload(request, "gemini-image")
    assert "imageConfig" not in payload["generationConfig"]
    assert payload["generationConfig"]["temperature"] == 0.2


def test_gpt_image_2_large_sizes_stay_within_documented_constraints():
    width, height = map(int, OpenAIProvider._map_images_api_size("4K", "gpt-image-2.5").split("x"))
    assert max(width, height) <= 3840
    assert width * height <= 8_294_400
    assert width % 16 == height % 16 == 0


@pytest.mark.parametrize(
    "payload,cost",
    [
        ({"n": 3, "size": "3840x2160"}, 12),
        ({"n": 2, "resolution": "2k"}, 4),
        ({"generationConfig": {"imageConfig": {"imageSize": "4K"}}}, 4),
        ({"parameters": {"sampleCount": 4, "width": 2048, "height": 2048}}, 8),
        ({"n": 1, "size": "1536x1024"}, 1),
    ],
)
def test_cost_counts_effective_output_and_size(payload, cost):
    assert OpenAIImagesProvider(None).estimate_cost(payload) == cost


@pytest.mark.parametrize(
    "payload",
    [
        {"n": 11},
        {"n": True},
        {"parameters": {"sampleCount": 5}},
        {"size": "incorrect"},
        {"width": -1},
        {"resolution": 4096},
    ],
)
def test_cost_rejects_invalid_numbers_and_sizes(payload):
    with pytest.raises(ValueError):
        OpenAIImagesProvider(None).estimate_cost(payload)


async def test_manager_prices_merged_extra_body_before_generation():
    manager = ProviderManager()
    provider = OpenAIImagesProvider(None)

    async def get_provider(_):
        return provider

    manager._get_provider_instance = get_provider
    request = make_request()
    request.preset.extra_config = {"extra_body": {"n": 2, "size": "2048x2048"}}
    request.gen_config.extra_params = {"n": 3}
    assert await manager.get_request_cost(request) == 6


@pytest.mark.parametrize(
    "error",
    [
        PluginError(APIErrorType.SERVER_ERROR, "timeout", 408),
        PluginError(APIErrorType.SERVER_ERROR, "connection lost"),
        PluginError(APIErrorType.TRANSIENT_ERROR, "image download interrupted"),
    ],
)
async def test_uncertain_completion_never_automatically_resubmits(error):
    from plugin.utils import Err

    manager = ProviderManager()
    calls = []

    async def generate(request):
        calls.append(request.api_key)
        return Err(error)

    async def get_provider(_):
        return SimpleNamespace(generate=generate)

    manager._get_provider_instance = get_provider
    request = make_request()
    request.preset.api_keys = ["one", "two"]
    assert (await manager.generate(request)).is_err()
    assert len(calls) == 1


@pytest.mark.parametrize(
    "model,base,expected_endpoint,expected_field",
    [
        ("grok-imagine-image-2.0", "https://api.x.ai/v1", "images/edits", "image"),
        (
            "seedream-5.0-lite",
            "https://ark.cn-beijing.volces.com/api/v3",
            "images/generations",
            "image",
        ),
    ],
)
async def test_native_json_image_edit_protocols(model, base, expected_endpoint, expected_field):
    class NativeProvider(OpenAIImagesProvider):
        async def _request(self, request, url, payload, **kwargs):
            assert url.endswith(expected_endpoint)
            assert isinstance(payload, dict)
            image = payload[expected_field]
            if model.startswith("grok"):
                assert image["type"] == "image_url"
                assert image["url"].startswith("data:image/png;base64,")
            else:
                assert len(image) == 1
                assert image[0].startswith("data:image/png;base64,")
            return {"data": [{"b64_json": "aW1hZ2U="}]}

    request = make_request(image_bytes_list=[b"\x89PNG\r\n\x1a\nsource"])
    request.preset.model = model
    request.preset.api_base = base
    result = await NativeProvider(None).generate(request)
    assert result.is_ok()
    assert result.value.images == [b"image"]


def test_nested_null_is_removed_even_when_parent_is_new():
    assert OpenAIImagesProvider(None)._merge_dict(
        {}, {"parameters": {"seed": None, "steps": 5}}
    ) == {"parameters": {"steps": 5}}


async def test_google_imagen_is_rejected_before_wrong_native_endpoint():
    request = make_request()
    request.preset.model = "imagen-4"
    result = await GoogleProvider(None).generate(request)
    assert result.is_err()
    assert result.error.error_type is APIErrorType.INVALID_ARGUMENT


def test_seedream_native_defaults_and_sequential_generation_billing():
    request = make_request()
    request.preset.model = "doubao-seedream-5-0-lite-260128"
    request.preset.api_base = "https://ark.cn-beijing.volces.com/api/v3"
    provider = OpenAIImagesProvider(None)
    payload = provider._build_images_generations_payload(request)
    assert "n" not in payload
    assert payload["size"] == "2K"
    assert payload["sequential_image_generation"] == "disabled"
    request.gen_config.extra_params = {
        "size": "3K",
        "sequential_image_generation": "auto",
        "sequential_image_generation_options": {"max_images": 4},
    }
    payload = provider._build_images_generations_payload(request)
    assert provider.estimate_cost(payload) == 16


def test_gpt_image_2_nominal_2k_does_not_expand_to_4k_billing():
    provider = OpenAIImagesProvider(None)
    size = provider._map_images_api_size("2K", "gpt-image-2.5", "16:9")
    assert size == "2048x1152"
    assert provider.estimate_cost({"size": size}) == 2


async def test_billing_hint_multiplies_every_requested_image():
    manager = ProviderManager()
    provider = OpenAIImagesProvider(None)

    async def get_provider(_):
        return provider

    manager._get_provider_instance = get_provider
    request = make_request()
    request.gen_config.image_size = "4K"
    request.gen_config.extra_params = {"n": 3, "size": None}
    assert await manager.get_request_cost(request) == 12


@pytest.mark.parametrize("download_status", [401, 500])
async def test_failed_image_download_never_resubmits_or_cools_generation_key(download_status):
    posted = []

    async def generations(request):
        posted.append(await request.json())
        return web.json_response({"data": [{"url": f"http://127.0.0.1:{port}/download"}]})

    async def download(request):
        return web.Response(status=download_status, text="download host failure")

    app = web.Application()
    app.router.add_post("/v1/images/generations", generations)
    app.router.add_get("/download", download)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    manager = ProviderManager()
    request = make_request()
    request.preset.api_base = f"http://127.0.0.1:{port}"
    request.preset.api_keys = ["first-key", "second-key"]
    try:
        result = await manager.generate(request)
        assert result.is_err()
        assert result.error.error_type is APIErrorType.TRANSIENT_ERROR
        assert len(posted) == 1
        assert manager._cooldown_keys == {}
    finally:
        await manager.terminate()
        await runner.cleanup()
