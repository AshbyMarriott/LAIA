/**
 * A model reply rendered as Markdown. Uses a native view, so it needs the app's own build:
 * it doesn't work in Expo Go.
 *
 * Reply text is untrusted. Remote images are never loaded, because fetching one would let a
 * reply make the phone contact any server. Links open only when tapped, and only for the
 * schemes below.
 */

import { Linking, StyleSheet, Text } from 'react-native';
import {
  EnrichedMarkdownText,
  type LinkPressEvent,
  type MarkdownImageBlock,
  type MarkdownImageSource,
  type MarkdownStyle,
  type Md4cFlags,
} from 'react-native-enriched-markdown';

import { colors } from '@/src/theme/colors';

const OPENABLE_LINK = /^(https?|mailto):/i;

function openLink({ url }: LinkPressEvent) {
  if (OPENABLE_LINK.test(url)) {
    // Rejects when no app handles the link; there is nothing useful to do about it.
    Linking.openURL(url).catch(() => undefined);
  }
}

// An empty uri keeps the placeholder and requests nothing. Only works with flavor="github".
function blockImage(): MarkdownImageSource {
  return { uri: '' };
}

// Functions and style objects live outside the component so they stay stable across renders.
const renderers = {
  image: ({ altText }: MarkdownImageBlock) => (
    <Text style={styles.image}>[Image not loaded{altText ? `: ${altText}` : ''}]</Text>
  ),
};

const md4cFlags: Md4cFlags = {
  // Math support is left out of the build (package.json), so "$5 and $10" must stay text.
  latexMath: false,
  // Keep the model's single line breaks, as the plain-text bubble did.
  hardSoftBreaks: true,
};

export function MarkdownReply({ text }: { text: string }) {
  return (
    <EnrichedMarkdownText
      flavor="github"
      markdown={text}
      markdownStyle={markdownStyle}
      md4cFlags={md4cFlags}
      enableTaskListItemToggle={false}
      onLinkPress={openLink}
      renderers={renderers}
      resolveImageSource={blockImage}
    />
  );
}

const body = {
  color: colors.text,
  fontFamily: 'DMSans_400Regular',
  fontSize: 16,
  lineHeight: 22,
};

function heading(fontSize: number) {
  return {
    color: colors.text,
    fontFamily: 'SourceSerif4_600SemiBold',
    fontSize,
    lineHeight: Math.round(fontSize * 1.3),
    marginTop: 8,
    marginBottom: 6,
  };
}

const markdownStyle: MarkdownStyle = {
  paragraph: { ...body, marginTop: 0, marginBottom: 10 },
  h1: heading(22),
  h2: heading(20),
  h3: heading(18),
  h4: heading(17),
  h5: heading(16),
  h6: heading(16),
  list: { ...body, bulletColor: colors.accent, markerColor: colors.textMuted, marginBottom: 10 },
  // Each weight is its own font family, so "normal" stops the system faking a second bold.
  strong: { fontFamily: 'DMSans_600SemiBold', fontWeight: 'normal' },
  em: { fontFamily: 'DMSans_400Regular_Italic', fontStyle: 'normal' },
  link: { color: colors.accent, underline: true },
  code: { color: colors.text, backgroundColor: colors.bgInput, borderColor: colors.border },
  codeBlock: {
    color: colors.text,
    fontSize: 14,
    lineHeight: 20,
    backgroundColor: colors.bg,
    borderColor: colors.border,
    borderWidth: 1,
    borderRadius: 8,
    padding: 10,
    marginBottom: 10,
  },
  blockquote: {
    ...body,
    color: colors.textMuted,
    borderColor: colors.accentSoft,
    backgroundColor: 'transparent',
    marginBottom: 10,
  },
  table: {
    ...body,
    fontSize: 14,
    lineHeight: 20,
    headerFontFamily: 'DMSans_600SemiBold',
    headerBackgroundColor: colors.bgInput,
    headerTextColor: colors.text,
    rowEvenBackgroundColor: colors.bgElevated,
    rowOddBackgroundColor: colors.assistantBubble,
    borderColor: colors.border,
    marginBottom: 10,
  },
  taskList: {
    checkedColor: colors.accent,
    borderColor: colors.textMuted,
    checkmarkColor: colors.accentText,
    checkedTextColor: colors.textMuted,
  },
  thematicBreak: { color: colors.border, marginTop: 8, marginBottom: 12 },
};

const styles = StyleSheet.create({
  image: {
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 14,
    marginBottom: 10,
  },
});
