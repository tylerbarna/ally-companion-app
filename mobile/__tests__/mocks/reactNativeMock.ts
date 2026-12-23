import React from 'react';

const createMockComponent = (name: string) => {
  const Comp: React.FC<Record<string, unknown>> = ({ children, ...props }) =>
    React.createElement(name, props, children as React.ReactNode);
  Comp.displayName = name;
  return Comp;
};

export const View = createMockComponent('View');
export const Text = createMockComponent('Text');
export const Pressable = createMockComponent('Pressable');
export const ScrollView = createMockComponent('ScrollView');
export const Modal = createMockComponent('Modal');
export const TextInput = createMockComponent('TextInput');
export const Switch = createMockComponent('Switch');
export const RefreshControl = createMockComponent('RefreshControl');

export const Platform = {
  OS: 'ios',
  select: <T>(spec: { ios?: T; android?: T; default?: T }): T | undefined =>
    spec.ios ?? spec.default,
};

export function useColorScheme(): 'light' | 'dark' {
  return 'dark';
}

export const StyleSheet = {
  create: <T extends Record<string, unknown>>(styles: T): T => styles,
};
