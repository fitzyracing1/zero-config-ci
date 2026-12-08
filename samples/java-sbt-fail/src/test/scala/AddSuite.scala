class AddSuite extends munit.FunSuite {
  test("deliberately failing") {
    assertEquals(Add.add(2, 3), 6)
  }
}
