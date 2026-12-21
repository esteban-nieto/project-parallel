import { fn } from 'storybook/test'
import AudioRecorder from './AudioRecorder'

export default {
  title: 'Componentes/AudioRecorder',
  component: AudioRecorder,
  args: { onSubido: fn() },
  decorators: [
    (Story) => (
      <div className="card p-6 max-w-md">
        <Story />
      </div>
    ),
  ],
}

export const Inicial = {}
