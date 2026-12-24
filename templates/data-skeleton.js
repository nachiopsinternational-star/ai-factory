// Template: data.js skeleton. Copy and replace with real content.
window.STORE = {
  brand: "Template Store",
  tagline: "Premium products for everyday life",
  currency: "$",
  categories: [
    { id: "cat-1", name: "Category one", blurb: "Short description." },
    { id: "cat-2", name: "Category two", blurb: "Short description." },
    { id: "cat-3", name: "Category three", blurb: "Short description." },
    { id: "cat-4", name: "Category four", blurb: "Short description." }
  ],
  products: [
    {
      id: "p-1",
      name: "Product name one",
      category: "cat-1",
      price: 49,
      rating: 4.8,
      reviews: 124,
      description: "First sentence describing what it is. Second sentence about origin or use.",
      badge: "New",
      imageHue: 210
    },
    {
      id: "p-2",
      name: "Product name two",
      category: "cat-2",
      price: 35,
      rating: 4.6,
      reviews: 89,
      description: "First sentence describing what it is. Second sentence about origin or use.",
      imageHue: 120
    }
  ],
  testimonials: [
    { name: "Jane D.", role: "Customer", quote: "Great quality and fast shipping." },
    { name: "John S.", role: "Customer", quote: "Love the design and the cart works perfectly." }
  ],
  faqs: [
    { q: "What is your return policy?", a: "30 days, no questions asked." },
    { q: "How long does shipping take?", a: "3-5 business days." }
  ],
  contact: {
    address: "123 Main St, City, State 12345",
    phone: "(555) 123-4567",
    email: "hello@example.com",
    hours: "Mon-Fri 9am-6pm"
  }
};
