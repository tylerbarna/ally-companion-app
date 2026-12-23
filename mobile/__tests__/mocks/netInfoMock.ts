type NetInfoListener = (state: { isConnected: boolean; type: string }) => void;

const listeners = new Set<NetInfoListener>();

const NetInfoMock = {
  addEventListener(listener: NetInfoListener): () => void {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
  async fetch(): Promise<{ isConnected: boolean; type: string }> {
    return { isConnected: true, type: 'wifi' };
  },
};

export default NetInfoMock;
