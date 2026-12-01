import {Composition, registerRoot, Still} from 'remotion';
import {Demo, Poster, duration, fps} from './Demo';
import '@fontsource/barlow-condensed/latin-700.css';
import '@fontsource/barlow-condensed/latin-800.css';
import '@fontsource/ibm-plex-mono/latin-500.css';
import '@fontsource/instrument-sans/latin-500.css';
import '@fontsource/instrument-sans/latin-600.css';
import './style.css';

const Root = () => (
  <>
    <Composition id="KogarasuDemo" component={Demo} width={1920} height={1080} fps={fps} durationInFrames={Math.round(duration * fps)} />
    <Still id="KogarasuPoster" component={Poster} width={1600} height={750} />
  </>
);

registerRoot(Root);
