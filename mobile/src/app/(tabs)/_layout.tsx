import React from 'react';
import { Tabs, useRouter } from 'expo-router';
import {
  FolderOpen,
  Gamepad2,
  HardDrive,
  Home,
  Package,
  Settings,
  Sliders,
} from 'lucide-react-native';
import { Pressable } from 'react-native';
import { useThemeColors } from '../../theme/palette';

export default function TabsLayout(): React.ReactElement {
  const colors = useThemeColors();
  const router = useRouter();

  return (
    <Tabs
      screenOptions={{
        headerStyle: { backgroundColor: colors.surface },
        headerTintColor: colors.textPrimary,
        tabBarStyle: {
          backgroundColor: colors.surface,
          borderTopColor: colors.border,
        },
        tabBarActiveTintColor: colors.accent,
        tabBarInactiveTintColor: colors.textSecondary,
        headerRight: () => (
          <Pressable
            onPress={() => router.push('/settings')}
            accessibilityRole="button"
            accessibilityLabel="Open Settings"
            testID="header-settings-button"
            style={{ paddingHorizontal: 14, paddingVertical: 6 }}
          >
            <Settings size={20} color={colors.textPrimary} />
          </Pressable>
        ),
      }}
    >
      <Tabs.Screen
        name="index"
        options={{
          title: 'Overview',
          tabBarButtonTestID: 'tab-overview',
          tabBarIcon: ({ color, size }) => <Home size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="storage"
        options={{
          title: 'Storage',
          tabBarButtonTestID: 'tab-storage',
          tabBarIcon: ({ color, size }) => <HardDrive size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="saves"
        options={{
          title: 'Saves',
          tabBarButtonTestID: 'tab-saves',
          tabBarIcon: ({ color, size }) => <FolderOpen size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="mods"
        options={{
          title: 'Mods',
          tabBarButtonTestID: 'tab-mods',
          tabBarIcon: ({ color, size }) => <Package size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="controls"
        options={{
          title: 'Controls',
          tabBarButtonTestID: 'tab-controls',
          tabBarIcon: ({ color, size }) =>
            size > 0 ? <Sliders size={size} color={color} /> : <Gamepad2 size={20} color={color} />,
        }}
      />
    </Tabs>
  );
}
