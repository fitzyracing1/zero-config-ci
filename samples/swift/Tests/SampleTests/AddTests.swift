import XCTest
@testable import Sample

final class AddTests: XCTestCase {
    func testAdds() {
        XCTAssertEqual(add(2, 3), 5)
    }
}
