/** @type {import('jest').Config} */
module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/__tests__', '<rootDir>/src', '<rootDir>/modules'],
  testMatch: ['**/__tests__/**/*.test.ts', '**/__tests__/**/*.test.tsx'],
  moduleFileExtensions: ['ts', 'tsx', 'js', 'jsx', 'mjs', 'json'],
  moduleNameMapper: {
    '^@/(.*)$': '<rootDir>/src/$1',
    '^ally-tls$': '<rootDir>/modules/ally-tls/index.ts',
    '^react-native$': '<rootDir>/__tests__/mocks/reactNativeMock.ts',
    '^expo-secure-store$': '<rootDir>/__tests__/mocks/expoSecureStoreMock.ts',
    '^expo-local-authentication$': '<rootDir>/__tests__/mocks/expoLocalAuthMock.ts',
    '^expo-crypto$': '<rootDir>/__tests__/mocks/expoCryptoMock.ts',
    '^expo-file-system$': '<rootDir>/__tests__/mocks/expoFileSystemMock.ts',
    '^@react-native-community/netinfo$': '<rootDir>/__tests__/mocks/netInfoMock.ts',
  },
  transform: {
    '^.+\\.(t|j|mj)sx?$': [
      'ts-jest',
      {
        tsconfig: {
          target: 'ES2022',
          module: 'CommonJS',
          moduleResolution: 'node',
          jsx: 'react-jsx',
          allowJs: true,
          esModuleInterop: true,
          allowSyntheticDefaultImports: true,
          strict: true,
          skipLibCheck: true,
        },
      },
    ],
  },
  transformIgnorePatterns: [
    'node_modules/(?!(@noble|zustand|lucide-react-native|expo-modules-core)/)',
  ],
};
