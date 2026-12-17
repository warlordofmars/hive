// Copyright (c) 2026 John Carter. All rights reserved.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("@/analytics.js", () => ({ trackEvent: vi.fn(), trackPageView: vi.fn() }));

import { trackEvent } from "@/analytics.js";
import HomePage, { HOOK_POSTER_SRC, HOOK_VIDEO_SRC, prefersReducedMotion } from "./HomePage.jsx";

function renderHome() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route path="/" element={<HomePage />} />
        <Route path="/app" element={<div>App page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

function stubReducedMotion(matches) {
  vi.stubGlobal("matchMedia", (query) => ({
    matches: query.includes("reduced-motion") ? matches : false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
  }));
}

describe("HomePage", () => {
  let playSpy;
  let pauseSpy;

  beforeEach(() => {
    playSpy = vi
      .spyOn(HTMLMediaElement.prototype, "play")
      .mockImplementation(() => Promise.resolve());
    pauseSpy = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });

  it("renders the hook headline and lede", async () => {
    await act(async () => renderHome());
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(
      "Your agents forget. Hive remembers.",
    );
    expect(screen.getByText(/For developers running AI agents/)).toBeTruthy();
    expect(screen.getByText(/Shared, persistent memory for every agent you run/)).toBeTruthy();
  });

  it("renders the MCP client chips", async () => {
    await act(async () => renderHome());
    for (const c of ["Claude Code", "Claude Desktop", "Cursor", "ChatGPT", "Continue", "Any MCP client"]) {
      expect(screen.getByText(c, { selector: "li" })).toBeTruthy();
    }
  });

  it("renders all feature cards including agent messaging", async () => {
    await act(async () => renderHome());
    expect(screen.getByText("Memory that survives the session")).toBeTruthy();
    expect(screen.getByText("One Hive, many agents")).toBeTruthy();
    expect(screen.getByText("Agents that talk to each other")).toBeTruthy();
    expect(screen.getByText("reviewer › inbox")).toBeTruthy();
  });

  it("renders the three numbered steps", async () => {
    await act(async () => renderHome());
    expect(screen.getByText("Sign in with Google")).toBeTruthy();
    expect(screen.getByText("Connect your MCP client")).toBeTruthy();
    expect(screen.getByText('Say "remember"')).toBeTruthy();
    expect(screen.getByText("3")).toBeTruthy();
  });

  it("renders the logo, nav Sign in and footer from PageLayout", async () => {
    const { container } = await act(async () => renderHome());
    expect(container.querySelector('img[alt="Hive"]').getAttribute("src")).toBe("/logo.svg");
    expect(screen.getByText("Sign in")).toBeTruthy();
    expect(screen.getByText(/© 2026 Hive/)).toBeTruthy();
  });

  it("renders two Google signup CTAs", async () => {
    await act(async () => renderHome());
    expect(screen.getAllByText("Sign up free with Google")).toHaveLength(2);
    expect(screen.getAllByTestId("google-mark")).toHaveLength(2);
  });

  it("hero CTA tracks the click and navigates to /app", async () => {
    await act(async () => renderHome());
    fireEvent.click(screen.getAllByText("Sign up free with Google")[0]);
    expect(trackEvent).toHaveBeenCalledWith("cta_click", { cta_location: "hero" });
    expect(screen.getByText("App page")).toBeTruthy();
  });

  it("final CTA tracks its own location", async () => {
    await act(async () => renderHome());
    fireEvent.click(screen.getAllByText("Sign up free with Google")[1]);
    expect(trackEvent).toHaveBeenCalledWith("cta_click", { cta_location: "final" });
  });

  it("autoplays the hook video muted, looped and inline", async () => {
    const { container } = await act(async () => renderHome());
    const video = container.querySelector("video");
    expect(video.getAttribute("src")).toBe(HOOK_VIDEO_SRC);
    expect(video.getAttribute("poster")).toBe(HOOK_POSTER_SRC);
    expect(video.autoplay).toBe(true);
    expect(video.muted).toBe(true);
    expect(video.loop).toBe(true);
    expect(video.hasAttribute("playsinline")).toBe(true);
    expect(video.controls).toBe(false);
    expect(pauseSpy).not.toHaveBeenCalled();
  });

  it("sound toggle unmutes, restarts and tracks, then mutes again", async () => {
    const { container } = await act(async () => renderHome());
    const video = container.querySelector("video");
    const button = screen.getByRole("button", { name: /Sound on/ });
    expect(button.getAttribute("aria-pressed")).toBe("false");

    video.currentTime = 12;
    await act(async () => fireEvent.click(button));
    expect(video.muted).toBe(false);
    expect(video.currentTime).toBe(0);
    expect(playSpy).toHaveBeenCalledTimes(1);
    expect(trackEvent).toHaveBeenCalledWith("hook_video_sound_on");
    const offButton = screen.getByRole("button", { name: /Sound off/ });
    expect(offButton.getAttribute("aria-pressed")).toBe("true");

    await act(async () => fireEvent.click(offButton));
    expect(video.muted).toBe(true);
    expect(playSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /Sound on/ })).toBeTruthy();
  });

  // jsdom never plays media, so mirror the browser: play()/pause() update
  // `paused` and fire the matching event.
  function wireMediaEvents(video, { rejectPlay = false } = {}) {
    let isPaused = false;
    Object.defineProperty(video, "paused", { configurable: true, get: () => isPaused });
    pauseSpy.mockImplementation(() => {
      isPaused = true;
      fireEvent.pause(video);
    });
    playSpy.mockImplementation(() => {
      if (rejectPlay) return Promise.reject(new Error("NotAllowedError"));
      isPaused = false;
      fireEvent.play(video);
      return Promise.resolve();
    });
    // Autoplay starting.
    act(() => {
      fireEvent.play(video);
    });
  }

  it("offers Play video until autoplay actually starts (e.g. when blocked)", async () => {
    const { container } = await act(async () => renderHome());
    expect(screen.getByRole("button", { name: "Play video" })).toBeTruthy();
    await act(async () => fireEvent.play(container.querySelector("video")));
    expect(screen.getByRole("button", { name: "Pause video" })).toBeTruthy();
  });

  it("pause button stops the looping video and play resumes it", async () => {
    const { container } = await act(async () => renderHome());
    wireMediaEvents(container.querySelector("video"));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Pause video" })));
    expect(pauseSpy).toHaveBeenCalledTimes(1);
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Play video" })));
    expect(playSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Pause video" })).toBeTruthy();
  });

  it("stays on Play video when resuming is blocked", async () => {
    const { container } = await act(async () => renderHome());
    wireMediaEvents(container.querySelector("video"), { rejectPlay: true });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Pause video" })));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Play video" })));
    expect(playSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Play video" })).toBeTruthy();
  });

  it("Sound on after pausing restarts playback and restores the pause control", async () => {
    const { container } = await act(async () => renderHome());
    wireMediaEvents(container.querySelector("video"));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Pause video" })));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: /Sound on/ })));
    expect(screen.getByRole("button", { name: "Pause video" })).toBeTruthy();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Pause video" })));
    expect(pauseSpy).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Play video" })).toBeTruthy();
  });

  it("swallows a rejected play() when the browser blocks audio", async () => {
    playSpy.mockImplementation(() => Promise.reject(new Error("NotAllowedError")));
    const { container } = await act(async () => renderHome());
    await act(async () => fireEvent.click(screen.getByRole("button", { name: /Sound on/ })));
    expect(container.querySelector("video").muted).toBe(false);
  });

  it("respects prefers-reduced-motion: no autoplay, native controls, no sound toggle", async () => {
    stubReducedMotion(true);
    const { container } = await act(async () => renderHome());
    const video = container.querySelector("video");
    expect(video.autoplay).toBe(false);
    expect(video.controls).toBe(true);
    expect(pauseSpy).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /Sound on/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /(Pause|Play) video/ })).toBeNull();
  });
});

describe("prefersReducedMotion", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is false when matchMedia is unavailable", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(prefersReducedMotion()).toBe(false);
  });

  it("reflects the media query result", () => {
    stubReducedMotion(true);
    expect(prefersReducedMotion()).toBe(true);
    stubReducedMotion(false);
    expect(prefersReducedMotion()).toBe(false);
  });
});
