// Check-then-act across an await: the guard is dropped, then the state is written.
async fn reserve(state: &Mutex<State>) {
    if state.lock().unwrap().stock > 0 {
        notify().await;
        state.lock().unwrap().stock -= 1;
    }
}
