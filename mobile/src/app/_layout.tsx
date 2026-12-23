import React, { useEffect } from 'react';
import NetInfo from '@react-native-community/netinfo';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { useCompanionStore } from '../store/companionStore';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 10_000,
    },
  },
});

export default function RootLayout(): React.ReactElement {
  const probeAndRefreshAll = useCompanionStore((s) => s.probeAndRefreshAll);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const isDemoMode = useCompanionStore((s) => s.isDemoMode);

  useEffect(() => {
    if (!activeDeviceId && !isDemoMode) {
      return;
    }
    const unsubscribe = NetInfo.addEventListener(() => {
      void probeAndRefreshAll();
    });
    return () => {
      unsubscribe();
    };
  }, [activeDeviceId, isDemoMode, probeAndRefreshAll]);

  return (
    <SafeAreaProvider>
      <QueryClientProvider client={queryClient}>
        <StatusBar style="auto" />
        <Stack screenOptions={{ headerShown: false }}>
          <Stack.Screen name="(tabs)" />
          <Stack.Screen name="onboarding/index" />
          <Stack.Screen
            name="onboarding/pair"
            options={{ headerShown: true, title: 'Pair Device' }}
          />
          <Stack.Screen
            name="settings"
            options={{ headerShown: true, title: 'Settings & Safety' }}
          />
        </Stack>
      </QueryClientProvider>
    </SafeAreaProvider>
  );
}
