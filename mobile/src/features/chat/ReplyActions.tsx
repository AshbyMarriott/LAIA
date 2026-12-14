/**
 * Actions under a model reply: copy it, and show the reasoning the model wrote before it.
 *
 * Reasoning is untrusted model output, so it is shown as plain selectable text, never as
 * Markdown: no links to open and no images to load.
 */

import * as Clipboard from 'expo-clipboard';
import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { colors } from '@/src/theme/colors';

interface Props {
  text: string;
  reasoning?: string | null;
}

export function ReplyActions({ text, reasoning }: Props) {
  const [copied, setCopied] = useState(false);
  const [showReasoning, setShowReasoning] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timer.current) {
        clearTimeout(timer.current);
      }
    };
  }, []);

  async function copy() {
    try {
      await Clipboard.setStringAsync(text);
    } catch {
      return;
    }
    setCopied(true);
    if (timer.current) {
      clearTimeout(timer.current);
    }
    timer.current = setTimeout(() => setCopied(false), 1500);
  }

  return (
    <View style={styles.wrap}>
      <View style={styles.row}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Copy reply"
          onPress={() => void copy()}
          hitSlop={8}
          style={({ pressed }) => [styles.action, pressed && styles.pressed]}
        >
          <Text style={styles.actionText}>{copied ? 'Copied' : 'Copy'}</Text>
        </Pressable>
        {reasoning ? (
          <Pressable
            accessibilityRole="button"
            accessibilityState={{ expanded: showReasoning }}
            onPress={() => setShowReasoning((v) => !v)}
            hitSlop={8}
            style={({ pressed }) => [styles.action, pressed && styles.pressed]}
          >
            <Text style={styles.actionText}>
              {showReasoning ? 'Hide reasoning' : 'View reasoning'}
            </Text>
          </Pressable>
        ) : null}
      </View>
      {reasoning && showReasoning ? (
        <View style={styles.reasoning}>
          <Text selectable style={styles.reasoningText}>
            {reasoning}
          </Text>
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: {
    marginTop: -4,
    marginBottom: 12,
    paddingHorizontal: 20,
  },
  row: {
    flexDirection: 'row',
    gap: 16,
  },
  action: {
    paddingVertical: 2,
  },
  actionText: {
    color: colors.textDim,
    fontFamily: 'DMSans_500Medium',
    fontSize: 12,
  },
  pressed: {
    opacity: 0.6,
  },
  reasoning: {
    marginTop: 8,
    marginRight: 32,
    borderLeftWidth: 2,
    borderLeftColor: colors.border,
    paddingLeft: 10,
    paddingVertical: 4,
  },
  reasoningText: {
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular_Italic',
    fontSize: 13,
    lineHeight: 19,
  },
});
