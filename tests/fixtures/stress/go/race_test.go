package racefix

import "testing"

// A known data race: two goroutines increment n with no synchronization.
func TestCounter(t *testing.T) {
	n := 0
	done := make(chan bool)
	go func() { n++; done <- true }()
	n++
	<-done
	_ = n
}
