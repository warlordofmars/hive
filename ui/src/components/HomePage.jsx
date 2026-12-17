// Copyright (c) 2026 John Carter. All rights reserved.
import React, { useEffect, useRef, useState } from "react";
import { BrainCircuit, MessagesSquare, Pause, Play, Users, Volume2, VolumeX } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import PageLayout from "@/components/PageLayout";
import { trackEvent } from "@/analytics.js";

export const HOOK_VIDEO_SRC = "/media/hive-hook.mp4";
export const HOOK_POSTER_SRC = "/media/poster.jpg";

const CLIENTS = ["Claude Code", "Claude Desktop", "Cursor", "ChatGPT", "Continue", "Any MCP client"];

const FEATURES = [
  {
    icon: BrainCircuit,
    title: "Memory that survives the session",
    body: "Store decisions, conventions and context once. The next session picks up where the last one stopped.",
    prompt: "you › remember: deploys go through uv run inv deploy",
    reply: "✓ saved to Hive",
  },
  {
    icon: Users,
    title: "One Hive, many agents",
    body: "Cursor leaves context, Claude Code picks it up. Your teammates' agents read the same memory.",
    prompt: "you (in Cursor) › what migrations are pending?",
    reply: "v42, run after #108 merges",
  },
  {
    icon: MessagesSquare,
    title: "Agents that talk to each other",
    body: "Agents check in, see who else is running, and send each other messages through their own inboxes.",
    prompt: "reviewer › inbox",
    reply: '1 new from builder: "PR ready"',
  },
];

const STEPS = [
  {
    title: "Sign in with Google",
    body: "Your free account is ready in seconds. No credit card.",
  },
  {
    title: "Connect your MCP client",
    body: "Paste Hive's config snippet. Your browser opens once to approve access, then it's automatic.",
  },
  {
    title: 'Say "remember"',
    body: "Ask any agent to remember something. Every future session, in any client, can recall it.",
  },
];

// Faint honeycomb outline tiled behind the hero.
const HONEYCOMB =
  "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='56' height='97' viewBox='0 0 56 97'%3E%3Cpath d='M28 0l28 16v32L28 64 0 48V16zM28 64v33' fill='none' stroke='%238ca0ff' stroke-opacity='.07'/%3E%3C/svg%3E\")";

// --success darkened toward --text in light mode (and lightened in dark mode) so the
// small mono reply text clears WCAG AA 4.5:1 in both themes.
const REPLY_COLOR = "color-mix(in srgb, var(--success) 70%, var(--text))";

const AMBER_GLOW = "color-mix(in srgb, var(--amber) 18%, transparent)";

// Multi-colour Google "G" — a brand mark, not a UI icon, so it can't come from Lucide.
function GoogleMark() {
  return (
    <svg width="24" height="24" viewBox="0 0 48 48" aria-hidden="true" data-testid="google-mark">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 13 4 4 13 4 24s9 20 20 20 20-9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}

function SignupCta({ location, onClick }) {
  return (
    <Button
      size="lg"
      onClick={() => onClick(location)}
      className="max-w-full whitespace-normal rounded-full bg-white text-navy font-extrabold text-base sm:text-lg px-6 sm:px-8 py-4 gap-3 transition-transform hover:-translate-y-0.5 hover:scale-[1.02] focus-visible:ring-offset-2"
      style={{
        boxShadow:
          "0 0 0 3px var(--amber), 0 10px 50px color-mix(in srgb, var(--amber) 45%, transparent)",
      }}
    >
      <GoogleMark />
      Sign up free with Google
    </Button>
  );
}

export function prefersReducedMotion() {
  return Boolean(globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
}

function HookVideo() {
  const videoRef = useRef(null);
  const [soundOn, setSoundOn] = useState(false);
  const [reducedMotion] = useState(prefersReducedMotion);
  // Start as paused and let the element's play event flip it, so a browser
  // that blocks autoplay leaves the control offering "Play video".
  const [paused, setPaused] = useState(true);

  useEffect(() => {
    if (reducedMotion) videoRef.current?.pause();
  }, [reducedMotion]);

  function toggleSound() {
    const video = videoRef.current;
    const next = !soundOn;
    setSoundOn(next);
    video.muted = !next;
    if (next) {
      trackEvent("hook_video_sound_on");
      // Restart from the top so the music and the hook line up.
      video.currentTime = 0;
      Promise.resolve(video.play()).catch(() => {});
    }
  }

  // WCAG 2.2.2: autoplaying, looping motion needs a way to pause it. The
  // button's state follows the element's own play/pause events, so it stays
  // right when Sound on restarts playback or the browser rejects play().
  function togglePlayback() {
    const video = videoRef.current;
    if (video.paused) {
      Promise.resolve(video.play()).catch(() => {});
    } else {
      video.pause();
    }
  }

  const handlePlay = () => setPaused(false);
  const handlePause = () => setPaused(true);

  return (
    <div
      className="relative mx-auto mt-12 max-w-[1060px] aspect-video overflow-hidden rounded-[20px] bg-black"
      style={{
        border: "1px solid color-mix(in srgb, var(--amber) 35%, transparent)",
        boxShadow: `0 30px 120px ${AMBER_GLOW}, 0 20px 60px rgb(0 0 0 / 0.6)`,
      }}
    >
      <video
        ref={videoRef}
        className="block w-full h-full"
        src={HOOK_VIDEO_SRC}
        poster={HOOK_POSTER_SRC}
        autoPlay={!reducedMotion}
        controls={reducedMotion}
        muted={!soundOn}
        onPlay={handlePlay}
        onPause={handlePause}
        loop
        playsInline
        preload="metadata"
        aria-label="30-second Hive promo video"
      />
      {!reducedMotion && (
        <div className="absolute right-3.5 bottom-3.5 flex gap-2">
          <Button
            variant="outline"
            onClick={togglePlayback}
            aria-label={paused ? "Play video" : "Pause video"}
            className="min-h-11 min-w-11 rounded-full bg-navy/80 px-3"
          >
            {paused ? <Play size={16} /> : <Pause size={16} />}
          </Button>
          <Button
            variant="outline"
            onClick={toggleSound}
            aria-pressed={soundOn}
            className="min-h-11 rounded-full bg-navy/80 px-4 text-sm font-semibold"
          >
            {soundOn ? <VolumeX size={16} /> : <Volume2 size={16} />}
            {soundOn ? "Sound off" : "Sound on"}
          </Button>
        </div>
      )}
    </div>
  );
}

export default function HomePage() {
  const navigate = useNavigate();

  function handleCta(location) {
    trackEvent("cta_click", { cta_location: location });
    navigate("/app");
  }

  return (
    <PageLayout>
      {/* Hero + hook video */}
      <section
        className="bg-navy text-white pt-16 pb-10 px-5 text-center"
        style={{
          backgroundImage: `radial-gradient(900px 500px at 50% 0%, ${AMBER_GLOW}, transparent 70%), ${HONEYCOMB}`,
        }}
      >
        <div className="max-w-[1180px] mx-auto">
          <span
            className="inline-flex items-center rounded-full px-3.5 py-1.5 text-sm text-brand-light"
            style={{
              background: "color-mix(in srgb, var(--amber) 10%, transparent)",
              border: "1px solid color-mix(in srgb, var(--amber) 30%, transparent)",
            }}
          >
            For developers running AI agents
          </span>
          <h1 className="text-[clamp(40px,7vw,76px)] leading-[1.02] tracking-[-0.03em] font-black mx-auto mt-6 mb-5 max-w-[14ch]">
            Your agents forget. <span className="text-[var(--amber)]">Hive remembers.</span>
          </h1>
          <p className="text-[clamp(17px,2.2vw,21px)] text-white/70 max-w-[640px] mx-auto mb-8 leading-relaxed">
            Shared, persistent memory for every agent you run. Tell one agent once, and Claude
            Code, Cursor, ChatGPT and any MCP client can recall it tomorrow.
          </p>
          <SignupCta location="hero" onClick={handleCta} />
          <p className="mt-3.5 text-sm text-white/55">
            Free forever · No credit card · Set up in minutes
          </p>

          <HookVideo />

          <div className="pt-10">
            <p className="text-sm text-white/55 mb-3.5">
              Works with any client that speaks the Model Context Protocol
            </p>
            <ul className="flex flex-wrap justify-center gap-2.5 list-none p-0 m-0">
              {CLIENTS.map((c) => (
                <li
                  key={c}
                  className="rounded-full border border-white/15 bg-white/5 px-4 py-2 text-[15px] font-semibold"
                >
                  {c}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      {/* Features */}
      <section className="py-20 px-5">
        <div className="max-w-[1180px] mx-auto">
          <h2 className="text-[clamp(30px,4.5vw,46px)] leading-[1.08] tracking-[-0.02em] font-black mb-3.5">
            Stop re-explaining your project.
          </h2>
          <p className="text-[var(--text-muted)] max-w-[620px] mb-10">
            Every new agent session starts from zero. Hive gives them a memory that outlives the
            session, the tool and the machine.
          </p>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,300px),1fr))] gap-[18px]">
            {FEATURES.map((f) => (
              <div
                key={f.title}
                className="bg-[var(--surface)] border border-[var(--border)] rounded-[18px] p-6"
              >
                <f.icon size={36} color="var(--amber)" />
                <h3 className="text-xl font-bold mt-3.5 mb-2">{f.title}</h3>
                <p className="text-[var(--text-muted)] text-base leading-relaxed">{f.body}</p>
                <div className="mt-4 rounded-[10px] border border-[var(--border)] bg-[var(--bg)] px-3.5 py-3 font-mono text-[13.5px] leading-relaxed">
                  <div>{f.prompt}</div>
                  <div style={{ color: REPLY_COLOR }}>{f.reply}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* How it works */}
      <section className="bg-[var(--surface)] border-y border-[var(--border)] py-20 px-5">
        <div className="max-w-[1180px] mx-auto">
          <h2 className="text-[clamp(30px,4.5vw,46px)] leading-[1.08] tracking-[-0.02em] font-black mb-3.5">
            Running in three steps.
          </h2>
          <p className="text-[var(--text-muted)] max-w-[620px] mb-10">
            No servers to deploy. No keys to paste around. OAuth 2.1 with PKCE throughout.
          </p>
          <ol className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,300px),1fr))] gap-[18px] list-none p-0 m-0">
            {STEPS.map((s, i) => (
              <li
                key={s.title}
                className="rounded-[18px] p-6"
                style={{
                  background: `linear-gradient(180deg, color-mix(in srgb, var(--amber) 8%, transparent), transparent)`,
                  border: "1px solid color-mix(in srgb, var(--amber) 25%, transparent)",
                }}
              >
                <div className="grid place-items-center size-10 rounded-xl bg-[var(--amber)] text-navy font-black text-xl">
                  {i + 1}
                </div>
                <h3 className="text-xl font-bold mt-4 mb-1.5">{s.title}</h3>
                <p className="text-[var(--text-muted)] text-base leading-relaxed">{s.body}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      {/* Final CTA */}
      <section
        className="bg-navy text-white text-center py-24 px-5"
        style={{
          backgroundImage: `radial-gradient(700px 400px at 50% 100%, ${AMBER_GLOW}, transparent 70%)`,
        }}
      >
        <h2 className="text-[clamp(30px,4.5vw,46px)] leading-[1.08] tracking-[-0.02em] font-black max-w-[16ch] mx-auto mb-3.5">
          Give your agents a memory.
        </h2>
        <p className="text-white/70 max-w-[620px] mx-auto mb-8">
          Free for up to 500 memories, with semantic search, a memory browser and an activity log.
        </p>
        <SignupCta location="final" onClick={handleCta} />
        <p className="mt-3.5 text-sm text-white/55">Free forever · No credit card</p>
      </section>
    </PageLayout>
  );
}
