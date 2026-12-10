import { Component, ReactNode } from "react";

/** Shows the error and a way back instead of a blank screen when a page fails to draw. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error) {
    console.error("MigrateOS page error:", error);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="page">
        <div className="notice error" role="alert">
          <div>
            <b>This page could not be shown.</b> {this.state.error.message}
            <div className="row" style={{ marginTop: 10 }}>
              <button className="btn btn-sm" onClick={() => window.location.reload()}>Reload</button>
              <button className="btn btn-sm btn-ghost" onClick={() => this.setState({ error: null })}>Try again</button>
            </div>
            <div className="hint" style={{ marginTop: 8 }}>Your migration is safe: everything is saved on the server. If the server was restarting, Reload fixes it.</div>
          </div>
        </div>
      </div>
    );
  }
}
