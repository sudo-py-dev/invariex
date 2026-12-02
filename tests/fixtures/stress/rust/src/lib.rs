// A known data race through a raw static: two threads increment N with no sync.
static mut N: u64 = 0;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counter() {
        let h = std::thread::spawn(|| unsafe { for _ in 0..1000 { N += 1; } });
        unsafe { for _ in 0..1000 { N += 1; } }
        h.join().unwrap();
    }
}
