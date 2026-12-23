import type { ConfigContext, ExpoConfig } from 'expo/config';
import { withAndroidManifest, withPodfile, type ConfigPlugin } from 'expo/config-plugins';

import { version } from './package.json';

const NEARBY_WIFI_PERMISSION = 'android.permission.NEARBY_WIFI_DEVICES';
const FOREGROUND_DATA_SYNC_PERMISSION = 'android.permission.FOREGROUND_SERVICE_DATA_SYNC';

/**
 * Marks NEARBY_WIFI_DEVICES with neverForLocation on Android 13+ (API 33+)
 * so mDNS handheld discovery does not request physical location access, and
 * registers the ForegroundService dataSync type for long file transfers.
 */
const withAllyAndroidPermissions: ConfigPlugin = (expoConfig) =>
  withAndroidManifest(expoConfig, (modConfig) => {
    const manifest = modConfig.modResults.manifest;
    const permissions = manifest['uses-permission'] ?? [];

    const ensurePermission = (
      name: string,
      extraAttrs?: Record<string, string>,
    ): void => {
      const existing = permissions.find((entry) => entry.$?.['android:name'] === name);
      if (existing) {
        existing.$ = { ...existing.$, ...extraAttrs };
      } else {
        permissions.push({
          $: {
            'android:name': name,
            ...extraAttrs,
          },
        });
      }
    };

    ensurePermission(NEARBY_WIFI_PERMISSION, {
      'android:usesPermissionFlags': 'neverForLocation',
    });
    ensurePermission(FOREGROUND_DATA_SYNC_PERMISSION);
    manifest['uses-permission'] = permissions;

    const appNode = manifest.application?.[0];
    if (appNode) {
      const services = appNode.service ?? [];
      const serviceName = 'expo.modules.allytls.AllyTransferForegroundService';
      const hasService = services.some((svc) => svc.$?.['android:name'] === serviceName);
      if (!hasService) {
        services.push({
          $: {
            'android:name': serviceName,
            'android:exported': 'false',
            'android:foregroundServiceType': 'dataSync',
          },
        });
      }
      appNode.service = services;
    }

    return modConfig;
  });

/**
 * Xcode 26 rejects the copy of the "fmt" library that this React Native version ships.
 * Compiling that one library as C++17 skips the check it fails.
 */
const withXcode26Fmt: ConfigPlugin = (expoConfig) =>
  withPodfile(expoConfig, (modConfig) => {
    // React Native sets the C++ version for every library in this call, so the fix has to come after it.
    const reactNativeStep = /react_native_post_install\([\s\S]*?\n    \)\n/;
    const fix = `    installer.pods_project.targets.select { |t| t.name == 'fmt' }.each do |t|
      t.build_configurations.each do |c|
        c.build_settings['CLANG_CXX_LANGUAGE_STANDARD'] = 'c++17'
      end
    end
`;
    const podfile = modConfig.modResults.contents;
    if (!reactNativeStep.test(podfile)) {
      throw new Error('The Podfile has no React Native post_install step, so the fmt fix was not added.');
    }
    if (!podfile.includes(fix)) {
      modConfig.modResults.contents = podfile.replace(reactNativeStep, (step) => step + fix);
    }
    return modConfig;
  });

export default ({ config }: ConfigContext): ExpoConfig => {
  const baseConfig: ExpoConfig = {
    ...config,
    name: 'Ally Companion',
    slug: 'ally-companion',
    // Apple accepts only numbers here, so a test version such as 1.1.0-dev.1 shows as 1.1.0.
    version: version.split('-')[0],
    orientation: 'portrait',
    scheme: ['allypair', 'allycompanion'],
    userInterfaceStyle: 'automatic',
    newArchEnabled: true,
    ios: {
      supportsTablet: true,
      bundleIdentifier: 'io.allycompanion.mobile',
      infoPlist: {
        NSLocalNetworkUsageDescription:
          'Ally Companion discovers and connects directly to your paired Windows handheld or home computer on your local Wi-Fi network.',
        NSBonjourServices: ['_ally-companion._tcp'],
        NSCameraUsageDescription:
          'Ally Companion uses the camera to scan the one-time pairing QR code shown on your handheld or home computer.',
        NSFaceIDUsageDescription:
          'Ally Companion uses Face ID to confirm actions such as moving games, restoring save backups, formatting microSD storage, or unpairing.',
      },
    },
    android: {
      package: 'io.allycompanion.mobile',
      permissions: [
        NEARBY_WIFI_PERMISSION,
        'android.permission.FOREGROUND_SERVICE',
        FOREGROUND_DATA_SYNC_PERMISSION,
        'android.permission.USE_BIOMETRIC',
        'android.permission.CAMERA',
      ],
    },
    plugins: [
      'expo-router',
      'expo-secure-store',
      [
        'expo-local-authentication',
        {
          faceIDPermission:
            'Ally Companion uses Face ID to confirm actions such as moving games, restoring save backups, formatting microSD storage, or unpairing.',
        },
      ],
      [
        'expo-camera',
        {
          cameraPermission:
            'Ally Companion uses the camera to scan the one-time pairing QR code shown on your handheld or home computer.',
        },
      ],
    ],
    experiments: {
      typedRoutes: false,
    },
  };

  return withXcode26Fmt(withAllyAndroidPermissions(baseConfig));
};
