import React from 'react';

/**
 * Hidden inline SVG filter definitions for Chromium Liquid Glass refraction.
 * Zero external requests, zero external namespace strings.
 * Non-Chromium browsers gracefully ignore url(#...) on separate overlay layers
 * while retaining baseline CSS backdrop-filter blur/saturate.
 */
export default function GlassDefs() {
  return (
    <svg
      id="lg-defs"
      width="0"
      height="0"
      aria-hidden="true"
      focusable="false"
      style={{
        position: 'absolute',
        width: 0,
        height: 0,
        overflow: 'hidden',
        pointerEvents: 'none',
      }}
    >
      <defs>
        <filter
          id="lg-refract-soft"
          x="-4%"
          y="-4%"
          width="108%"
          height="108%"
          colorInterpolationFilters="sRGB"
        >
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.008 0.012"
            numOctaves="2"
            seed="7"
            result="lgNoise"
          />
          <feGaussianBlur
            in="lgNoise"
            stdDeviation="7"
            edgeMode="duplicate"
            result="lgSmooth"
          />
          <feDisplacementMap
            in="SourceGraphic"
            in2="lgSmooth"
            scale="6"
            xChannelSelector="R"
            yChannelSelector="G"
            result="lgBent"
          />
        </filter>
        <filter
          id="lg-refract-pill"
          x="-6%"
          y="-6%"
          width="112%"
          height="112%"
          colorInterpolationFilters="sRGB"
        >
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.014 0.018"
            numOctaves="2"
            seed="11"
            result="pillNoise"
          />
          <feGaussianBlur
            in="pillNoise"
            stdDeviation="5"
            edgeMode="duplicate"
            result="pillSmooth"
          />
          <feDisplacementMap
            in="SourceGraphic"
            in2="pillSmooth"
            scale="8"
            xChannelSelector="R"
            yChannelSelector="G"
            result="pillBent"
          />
        </filter>
      </defs>
    </svg>
  );
}
