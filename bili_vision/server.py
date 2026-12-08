"""Phase 0 probe. Never return expected visual answer as text."""
import html
import io
import json
import os
import secrets

from PIL import Image as PILImage, ImageDraw
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions

from .auth import BearerAuthMiddleware
from .oauth import SimpleOAuthProvider
from .audio_tools import audio_segment, random_tone_wav
from .limits import limiter
from .transcript_source import get_transcript as load_transcript
from .video_frames import add_label, build_grid, encode_png, frame_at, probe, timestamp_label
from .video_source import DEFAULT_VIDEO_URL, ensure_video, get_info

COLORS = {'red': '#e53935', 'blue': '#1565c0', 'green': '#218838', 'purple': '#8e24aa'}
SHAPES = ['circle', 'square', 'triangle']

def make_challenge():
    rng = secrets.SystemRandom()
    colors = rng.sample(list(COLORS), 3)
    shapes = rng.sample(SHAPES, 3)
    canvas = PILImage.new('RGB', (660, 240), 'white')
    draw = ImageDraw.Draw(canvas)
    for i, (color, shape) in enumerate(zip(colors, shapes)):
        x = 110 + 220*i
        coords = (x-65, 55, x+65, 185)
        if shape == 'circle': draw.ellipse(coords, fill=COLORS[color])
        elif shape == 'square': draw.rectangle(coords, fill=COLORS[color])
        else: draw.polygon([(x, 55), (x-65, 185), (x+65, 185)], fill=COLORS[color])
    stream = io.BytesIO()
    canvas.save(stream, format='PNG')
    return stream.getvalue(), list(zip(colors, shapes))



def _login_form(request_id: str, error: str) -> str:
    message = f'<p style="color:#b00020">{html.escape(error)}</p>' if error else ''
    return f'''<!doctype html>
<html><head><meta charset="utf-8"><title>BiliVision authorization</title></head>
<body style="font-family:system-ui;max-width:420px;margin:60px auto">
<h2>BiliVision</h2>
<p>Authorize the ChatGPT MCP connector for this BiliVision instance.</p>
{message}
<form method="post" action="/oauth/login">
  <input type="hidden" name="rid" value="{html.escape(request_id)}">
  <label>Access password<br><input type="password" name="password" autofocus style="width:100%;padding:8px;margin:8px 0"></label>
  <button type="submit" style="padding:8px 20px">Authorize</button>
</form>
</body></html>'''


def main():
    from mcp.server.fastmcp import FastMCP, Image, Audio
    from mcp.server.transport_security import TransportSecuritySettings

    # FastMCP enables DNS-rebinding protection for 127.0.0.1 and only allows
    # localhost Host headers. A public tunnel sends its own Host, so trust the
    # specific tunnel hostname(s) explicitly via BILIVISION_ALLOWED_HOSTS
    # (comma-separated) while keeping protection enabled. Unset = old behavior.
    extra_hosts = [
        host.strip()
        for host in os.environ.get('BILIVISION_ALLOWED_HOSTS', '').split(',')
        if host.strip()
    ]
    transport_security = None
    if extra_hosts:
        transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=['127.0.0.1:*', 'localhost:*', '[::1]:*', *extra_hosts],
            allowed_origins=[
                'http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*',
                *(f'https://{host}' for host in extra_hosts),
            ],
        )

    public_url = os.environ.get('BILIVISION_PUBLIC_URL', '').strip().rstrip('/')
    oauth_password = os.environ.get('BILIVISION_OAUTH_PASSWORD', '').strip()
    provider = None
    auth_settings = None
    if oauth_password:
        if not public_url:
            raise SystemExit('BILIVISION_PUBLIC_URL is required when OAuth is enabled')
        provider = SimpleOAuthProvider(public_url, public_url, oauth_password)
        auth_settings = AuthSettings(
            issuer_url=public_url,
            resource_server_url=public_url,
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
            validate_token_resource=True,
        )

    mcp = FastMCP(
        'BiliVision Probe',
        host='127.0.0.1',
        port=8765,
        stateless_http=True,
        json_response=True,
        transport_security=transport_security,
        auth_server_provider=provider,
        auth=auth_settings,
    )

    @mcp.custom_route('/healthz', methods=['GET'])
    async def healthz(request):
        return JSONResponse({'status': 'ok'})

    if provider is not None:
        @mcp.custom_route('/oauth/login', methods=['GET', 'POST'])
        async def oauth_login(request):
            if request.method == 'GET':
                request_id = request.query_params.get('rid', '')
                if not provider.pending_request(request_id):
                    return HTMLResponse('<h1>Invalid or expired authorization request</h1>', status_code=400)
                return HTMLResponse(_login_form(request_id, ''), status_code=200)

            form = await request.form()
            request_id = str(form.get('rid', ''))
            if not provider.pending_request(request_id):
                return HTMLResponse('<h1>Invalid or expired authorization request</h1>', status_code=400)
            if not provider.check_password(str(form.get('password', ''))):
                return HTMLResponse(_login_form(request_id, 'Wrong password.'), status_code=401)
            target = provider.approve(request_id)
            if not target:
                return HTMLResponse('<h1>Invalid or expired authorization request</h1>', status_code=400)
            return RedirectResponse(target, status_code=302)

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': False})
    def ping() -> str:
        """Verify basic text connectivity."""
        return 'BILIVISION_PROBE_OK'

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': False})
    def visual_probe() -> Image:
        """Return a fresh synthetic image for a visual perception test."""
        limiter.check_call('visual_probe')
        png, answer = make_challenge()
        print(json.dumps({'local_only_expected_left_to_right': answer}), flush=True)
        return Image(data=png, format='png')

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': True})
    def get_video_info(video_url: str = '') -> str:
        """Return metadata for any public Bilibili video.

        Includes video id, title, duration in seconds, resolution, fps, cache
        state and the current resource limits. Accepts BV links and b23.tv
        short links. Leave video_url empty to use the Phase 0 test video.
        """
        limiter.check_call('get_video_info')
        return json.dumps(get_info(video_url or DEFAULT_VIDEO_URL), ensure_ascii=False)

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': True})
    def get_frames(
        video_url: str = '',
        timestamps: list[float] | None = None,
        count: int = 9,
        grid: bool = True,
        columns: int = 3,
    ) -> list:
        """Return timestamped video frames as PNG image content blocks.

        Works for any public Bilibili video URL (BV link or b23.tv short link).
        timestamps: seconds from the start (one per frame, up to 12). Omit to
        sample `count` frames evenly across the video (1-12).
        grid: true returns one montage with every frame labelled mm:ss;
        false returns each frame as a separate image.
        Leave video_url empty to use the Phase 0 test video.
        """
        limiter.check_call('get_frames')
        path = ensure_video(video_url or DEFAULT_VIDEO_URL)
        meta = probe(path)
        duration = max(meta['duration_seconds'] - 0.05, 0.0)

        if timestamps:
            times = [min(max(float(value), 0.0), duration) for value in timestamps][:12]
        else:
            requested = max(1, min(int(count), 12))
            step = meta['duration_seconds'] / (requested + 1)
            times = [round(step * (index + 1), 2) for index in range(requested)]

        images = [frame_at(path, seconds) for seconds in times]
        labels = [timestamp_label(seconds) for seconds in times]
        print(json.dumps({'local_only_frame_times': times}), flush=True)

        if grid and len(images) > 1:
            montage = build_grid(images, labels, columns=columns)
            return [Image(data=encode_png(montage), format='png')]

        return [
            Image(data=encode_png(add_label(image, label)), format='png')
            for image, label in zip(images, labels)
        ]

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': False})
    def audio_probe() -> Audio:
        """Return a short random tone sequence as WAV audio.

        Listen to it and report how many tones you hear and whether the pitch
        rises or falls from the first tone to the last. If you cannot perceive
        audio at all, say so explicitly.
        """
        limiter.check_call('audio_probe')
        wav, meta = random_tone_wav()
        print(json.dumps({'local_only_audio_probe': meta}), flush=True)
        return Audio(data=wav, format='wav')

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': True})
    def get_audio(
        start: float = 0.0,
        end: float | None = None,
        video_url: str = '',
    ) -> Audio:
        """Return one segment of a public Bilibili video's audio (mono MP3).

        Works for any public Bilibili video URL (BV link or b23.tv short link).
        start/end are seconds; end defaults to the video end. Segments are
        capped at 60 seconds. Leave video_url empty to use the Phase 0 test
        video. If you cannot perceive audio, say so explicitly.
        """
        limiter.check_call('get_audio')
        path = ensure_video(video_url or DEFAULT_VIDEO_URL)
        duration = probe(path)['duration_seconds']
        start = max(0.0, min(float(start), max(duration - 0.2, 0.0)))
        end = duration if end is None else min(float(end), duration)
        if end <= start:
            end = min(duration, start + 10.0)
        end = min(end, start + 60.0)
        payload = audio_segment(path, start, end)
        print(json.dumps({'local_only_audio_segment': [round(start, 2), round(end, 2)]}), flush=True)
        return Audio(data=payload, format='mpeg')

    @mcp.tool(annotations={'readOnlyHint': True, 'openWorldHint': True})
    async def get_transcript(
        start: float = 0.0,
        end: float | None = None,
        video_url: str = '',
        subtitle_only: bool = False,
    ) -> str:
        """Return a timestamped transcript for [start, end) seconds.

        Works for any public Bilibili video URL (BV link or b23.tv short link).
        Prefers Bilibili subtitles when they cover the requested range;
        otherwise only the uncached parts of the range are transcribed locally.
        Set subtitle_only=true to return subtitles only: that mode never
        downloads the video, extracts audio, loads the ASR model or falls back
        to ASR. A subtitle-only request for a video without visible subtitles
        returns status=error with a stable error_class instead.
        Subtitle tracks need an optional local BiliBili login session
        (configured on the server, never passed through this tool); anonymous
        requests only see tracks that Bilibili exposes publicly.
        Returns JSON with video_id, source, language, start/end (echo),
        effective_start/effective_end, segments [{start, end, text}],
        full_text, complete, status, covered_ranges, missing_ranges,
        next_start (when partial), cache_hit, timings, model and subtitle
        metadata (state, source, language, generation_type, track info).
        A partial result means part of the range was not processed yet: call
        again with next_start to continue. Complete silence returns
        complete=true with an empty segments list, which is not an error.
        Leave video_url empty to use the Phase 0 test video.
        """
        limiter.check_call('get_transcript')
        import asyncio

        data = await asyncio.to_thread(
            load_transcript, video_url or DEFAULT_VIDEO_URL, start, end,
            subtitle_only=subtitle_only,
        )
        return json.dumps(data, ensure_ascii=False)

    token = os.environ.get('BILIVISION_ACCESS_TOKEN', '').strip()
    allow_anonymous = os.environ.get('BILIVISION_ALLOW_ANONYMOUS') == '1'
    if provider is None and not token and not allow_anonymous:
        raise SystemExit(
            'Authentication is required: set BILIVISION_OAUTH_PASSWORD (+ BILIVISION_PUBLIC_URL) '
            'for OAuth, or BILIVISION_ACCESS_TOKEN for local static-token mode. '
            'BILIVISION_ALLOW_ANONYMOUS=1 is for loopback development only.'
        )

    app = mcp.streamable_http_app()
    if provider is None and token:
        app.add_middleware(BearerAuthMiddleware, token=token)

    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get('BILIVISION_HOST', '127.0.0.1'),
        port=int(os.environ.get('BILIVISION_PORT', '8765')),
        log_level=os.environ.get('BILIVISION_LOG_LEVEL', 'info'),
    )

if __name__ == '__main__':
    main()
